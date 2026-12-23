from dataclasses import replace

import pytest

from eprjphys.core.ir import BoardGeometry, Component, Pad, StackupLayer, TraceSegment
from eprjphys.solvers.layout_audit import audit
from eprjphys.solvers.layout_gate import _power_issues


def circuit():
    b = BoardGeometry("bridge", stackup=[StackupLayer("top", 0, "copper", 35e-6)])
    b.components = [
        Component("U8", "QFN", "top", 0, 0, pin_functions={"1": "CSP", "2": "CSN"}),
        Component("R8", "shunt_Kelvin", "top", 8, 0, value="1m"),
        Component("C8", "passive", "top", 1, 0, value="1n"),
    ]
    for i, y in enumerate((-1, 1), 1):
        r = f"R{i}"
        b.components.append(Component(r, "0603", "top", 3, y, value="47"))
        for net, x0, x1, left, right in [
            (f"analog{i}", 0, 2, ("U8", str(i)), (r, "1")),
            (f"pickup{i}", 4, 8, (r, "2"), ("R8", str(i))),
        ]:
            for x, (ref, num) in [(x0, left), (x1, right)]:
                b.pads.append(Pad(ref, num, net, "top", x, y, 0.5, 0.5))
            b.traces.append(TraceSegment(net, "top", (x0, y), (x1, y), 0.2))
        b.pads.append(Pad("C8", str(i), f"analog{i}", "top", 1, y, 0.5, 0.5))
    return b


def test_balanced_and_disconnected():
    b = circuit()
    (pair,) = audit(b)["sense_pairs"]
    assert pair["status"] == "pass" and pair["skew_mm"] == 0
    assert pair["negative"]["centerline_mm"] == pytest.approx(6)
    assert pair["projected_loop_mm2"] == pytest.approx(16)
    assert len(pair["filter_contacts"]) == 2
    b.traces.pop()
    assert audit(b)["sense_pairs"][0]["status"] == "unchecked"


def test_no_false_sensor_or_mismatched_filters():
    b = circuit()
    b.components[-1] = replace(b.components[-1], value="100")
    assert "check_series_values" in audit(b)["sense_pairs"][0]["issues"]
    b.components[1] = replace(b.components[1], footprint="0805", value="2k")
    assert not audit(b)["sense_pairs"]


def test_empty_screen_requires_scope_review_but_ambiguous_is_unchecked():
    power = dict(stages=[], paths=[], unresolved=["no paths evaluated; supply --path FROM TO AMPS"])
    assert list(_power_issues(power))[0][1] == "review"
    power["unresolved"].append("missing input")
    assert all(issue[1] == "unchecked" for issue in _power_issues(power))
