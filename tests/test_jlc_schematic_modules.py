"""Repeated JLC schematic blocks connected through actual INSTANCE paths."""

from __future__ import annotations

import json

import pytest

from eprjphys.adapters.jlc_schematic import (
    extract_project_pinout,
    extract_schematic_layout_snapshot,
)


def _hierarchy(case: str = "") -> bytes:
    rows = []

    def add(kind, rid="", **body):
        header = json.dumps({"type": kind, "id": rid})
        rows.append(f"{header}||{json.dumps(body)}|")

    def doc(kind, uid):
        add("DOCHEAD", docType=kind, uuid=uid)

    # Paths and child-page records may precede their parent and symbol definitions.
    doc("INSTANCE", "top_$parent~second_$child")
    add("INSTANCE_ATTR", "c", Designator="C1" if case == "duplicate" else "C2")
    if case != "incomplete":
        add("INSTANCE_ATTR", "u", Designator="U2")
    if case == "conflict":
        doc("INSTANCE", "top_$parent~second_$different")
        add("INSTANCE_ATTR", "u", Designator="U7")

    doc("SCH_PAGE", "child")
    add("META", "m", schematic="template", title="P1")
    add("COMPONENT", "i", symbol="port", name="Vin", x=0)
    add("COMPONENT", "o", symbol="port", name="XXX" if case == "ports" else "Vout", x=50)
    add("COMPONENT", "c", symbol="passive", designator="C1", x=0)
    add("COMPONENT", "u", symbol="passive", designator="U1", x=0)
    add("WIRE", "in", dots=[0, 0, -10, 0], net="VIN")
    add("WIRE", "out", dots=[50, 0, 60, 0], net="VOUT")

    doc("SCH_PAGE", "parent")
    add("META", "m", schematic="top", title="P1")
    add("COMPONENT", "first", symbol="block", x=100)
    add("COMPONENT", "second", symbol="block", x=200)
    if case == "two_defaults":
        add("COMPONENT", "third", symbol="block", x=300)
    add("WIRE", "a", dots=[90, 0, 100, 0], net="SUPPLY")
    add("WIRE", "b", dots=[190, 0, 200, 0], net="SUPPLY")
    add("WIRE", "c", dots=[150, 0, 160, 0], net="A")
    add("WIRE", "d", dots=[250, 0, 260, 0])
    add("COMPONENT", "h", symbol="probe", designator="H1", x=260)

    doc("SYMBOL", "block")
    add("META", "m", docType=17, title="Module")
    add("ATTR", "des", key="Designator", value="CBB?")
    add("PIN", "pi", number="1", name="VIN", x=0)
    add("PIN", "po", number="2", name="VOUT", x=50)
    doc("SYMBOL", "passive")
    add("PIN", "p1", number="1", x=0)
    add("PIN", "p2", number="2", x=50)
    doc("SYMBOL", "probe")
    add("PIN", "p", number="1", x=0)
    doc("SYMBOL", "port")
    add("META", "m", docType=19)
    add("PIN", "p", number="1", x=0)
    doc("SCH", "template")
    add("META", "m", board="other" if case == "other_board" else "")
    doc("SCH", "top")
    add("META", "m", board="main")
    return "\n".join(rows).encode()


def test_module_pins_keep_unique_overrides_and_independent_parent_nets():
    data = _hierarchy()
    result = extract_project_pinout(data, schematic_board="main", include_pcb_parity=False)
    assert not result.parse_warnings
    expected = {
        "H1": {"1": "NET_AUTO_H1_1"},
        "U1": {"1": "SUPPLY", "2": "A"},
        "C1": {"1": "SUPPLY", "2": "A"},
        "U2": {"1": "SUPPLY", "2": "NET_AUTO_H1_1"},
        "C2": {"1": "SUPPLY", "2": "NET_AUTO_H1_1"},
    }
    assert {
        c.designator: {p.pin_number: p.net for p in c.pins} for c in result.components
    } == expected
    layout = extract_schematic_layout_snapshot(data)
    assert layout.netlist() == expected
    assert set(layout.pages) == {"P1", "P1/first/P1", "P1/second/P1"}


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("two_defaults", {"H1", "C2", "U2"}),
        ("incomplete", {"H1", "C1", "U1"}),
        ("duplicate", {"H1"}),
        ("conflict", {"H1"}),
        ("ports", {"H1"}),
        ("other_board", {"H1"}),
    ],
)
def test_unproven_modules_do_not_merge_or_guess_child_pins(case, expected):
    result = extract_project_pinout(
        _hierarchy(case), schematic_board="main", include_pcb_parity=False
    )
    assert {c.designator for c in result.components} == expected
    assert all(p.net != "CBB?" for p in result.iter_pins())
    assert any("unresolved module" in w for w in result.parse_warnings)
