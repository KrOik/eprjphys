"""Auto power-tree full-board and coupon integration tests."""

from __future__ import annotations

import pytest

from conftest import assert_seal_valid
from eprjphys.adapters import load_board
from eprjphys.adapters.topology import draft_project_intent
from eprjphys.core.intent import draft_power_intent_from_board, load_power_intent
from eprjphys.core.passive_fields import capacitor_fields
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.pipeline import run_integrity

pytestmark = pytest.mark.integration


# ===========================================================================
# Source: test_auto_power_tree.py
# ===========================================================================


@pytest.fixture(autouse=True)
def _local_telemetry(monkeypatch, tmp_path):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    reset_default_tracker()
    yield
    reset_default_tracker()


def coupon(tmp_path):
    """DC jack -> Schottky -> sense -> buck -> ferrite -> LDO, with two HF branches."""
    path = tmp_path / "multirail.kicad_pcb"
    rows = {
        "12V": 0,
        "PROTECTED": 1,
        "VIN": 2,
        "SW": 3,
        "VCORE": 4.5,
        "FB_A": 5.6,
        "VDDA": 6.7,
        "1V8": 7.8,
        "GND": 9,
        "NRST": 3.75,
    }
    ids = {net: i for i, net in enumerate(rows, 1)}
    lines = [
        "(kicad_pcb (version 20240108) (general (thickness 1.6))",
        '(layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))',
        '(gr_rect (start -1 -1) (end 21 10) (layer "Edge.Cuts"))',
    ]

    def segment(net, start, end, layer="F.Cu"):
        y = rows[net]
        w = 0.2 if net == "NRST" else 0.55
        lines.append(
            f"(segment (start {start} {y}) (end {end} {y}) (width {w}) "
            f'(layer "{layer}") (net {ids[net]}))'
        )

    for net, number in ids.items():
        lines.append(f'(net {number} "{net}")')
        if net != "GND":
            segment(net, 0, 20)
    segment("GND", 0, 5.5)
    segment("GND", 6.5, 20)
    segment("GND", 5.5, 6.5, "B.Cu")
    for x in (5.5, 6.5):
        lines.append(
            f'(via (at {x} 9) (size 0.65) (drill 0.3) (layers "F.Cu" "B.Cu") (net {ids["GND"]}))'
        )

    def part(ref, value, x, pads, props=None):
        package = "Capacitor_SMD:C_0603_1608Metric" if ref.startswith("C") else "Demo:Part"
        origin = rows[pads[0][0]]
        lines.append(
            f'(footprint "{package}" (layer "F.Cu") (at {x} {origin}) '
            f'(property "Reference" "{ref}") (property "Value" "{value}")'
        )
        for k, v in (props or {}).items():
            lines.append(f'(property "{k}" "{v}")')
        for i, (net, func) in enumerate(pads, 1):
            fn = f'(pinfunction "{func}")' if func else ""
            lines.append(
                f'(pad "{i}" smd rect (at 0 {rows[net] - origin}) (size 0.65 0.65) '
                f'(layers "F.Cu") (net {ids[net]} "{net}") {fn})'
            )
        lines.append(")")

    def pair(ref, value, x, src, dst, props=None):
        part(ref, value, x, [(src, ""), (dst, "")], props)

    part("J1", "DC-JACK", 1, [("12V", "VIN"), ("GND", "GND")])
    part("D2", "SS34", 2, [("12V", "A"), ("PROTECTED", "K")])
    pair("RS1", "10mΩ", 3, "PROTECTED", "VIN")
    pair("C1", "4.7uF", 4, "VIN", "GND", {"Description": "贴片电容 25V X7R ±10%"})
    pair("C2", "100nF", 5, "VIN", "GND", {"LCSC": "C14663"})
    # Only the sidecar symbol knows the converter's pin functions.
    part("U1", "TPS54331", 7, [("VIN", ""), ("SW", ""), ("FB_A", ""), ("GND", "")])
    part("D1", "SS34", 8, [("GND", "A"), ("SW", "K")])
    pair("L1", "4u7", 9, "SW", "VCORE", {"DCR": "30mΩ"})
    pair("R1", "31K25", 10, "VCORE", "FB_A")
    pair("R2", "10k", 11, "FB_A", "GND")
    pair("C3", "10uF", 12, "VCORE", "GND", {"LCSC Part #": "C19702"})
    part(
        "U2",
        "MCU",
        13,
        [("VCORE", "VDD"), ("GND", "GND")],
        {"Supply Current": "120mA", "Load Step": "50mA"},
    )
    pair("FB1", "600Ω@100MHz", 14, "VCORE", "VDDA", {"DCR": "0.025"})
    part("U3", "AP2112K-1.8", 15, [("VDDA", "VIN"), ("1V8", "VOUT"), ("GND", "GND")])
    pair("C4", "100nF", 16, "1V8", "GND", {"LCSC": "C1525"})
    part("U4", "Sensor", 18, [("1V8", "VCC"), ("GND", "GND")], {"工作电流": "2mA"})
    path.write_text("\n".join([*lines, ")"]), encoding="utf-8")
    path.with_suffix(".kicad_sch").write_text(
        """(kicad_sch
     (lib_symbols (symbol "Test:IC" (symbol "IC_1_1"
      (pin power_in line (name "VIN") (number "1"))
      (pin power_out line (name "PH") (number "2"))
      (pin input line (name "VSENSE") (number "3"))
      (pin power_in line (name "GND") (number "4")))))
     (symbol (lib_id "Test:IC") (unit 1) (property "Reference" "U1")
       (property "Value" "TPS54331") (property "Efficiency" "91%")))""",
        encoding="utf-8",
    )
    return path


@pytest.mark.watermark
def test_multirail_draft_and_full_pipeline(tmp_path):
    from eprjphys.core.readiness import evaluate_board_readiness
    from eprjphys.pipeline import run_draft_intent

    path = coupon(tmp_path)
    out = tmp_path / "power-intent.yaml"
    summary = run_draft_intent(path, out)
    first = out.read_bytes()
    run_draft_intent(path, out)
    assert first == out.read_bytes()
    assert summary["source_kind"] == "kicad_board"
    assert summary["inference_coverage"]["routed_switchers"] == 1
    board = load_board(path)
    intent = load_power_intent(out)
    assert intent.schema_version == "0.2" and intent.auto_inferred
    assert not any(x.confirmed for x in (*intent.regulators, *intent.loads, *intent.series_links))
    assert [(r.refdes, r.kind, r.voltage_v) for r in intent.regulators] == [
        ("J1", "source", 12.0),
        ("U1", "switcher", 3.3),
        ("U3", "ldo", 1.8),
    ]
    buck = intent.regulators[1]
    assert buck.efficiency_pct == 91 and buck.input_net == "VIN"
    assert buck.phases[0].refdes == "L1" and buck.phases[0].pins == ["2"]
    assert buck.phases[0].resistance_ohm == pytest.approx(0.03)
    assert any("R1/R2" in x and "confidence=high" in x for x in intent.provenance)
    assert [x.refdes for x in intent.series_links] == ["D2", "RS1", "FB1"]
    assert intent.series_links[0].diode == "D2"
    assert intent.series_links[1].resistance_ohm == pytest.approx(0.01)
    assert intent.series_links[2].resistance_ohm == pytest.approx(0.025)
    assert intent.loads[0].current_a == pytest.approx(0.12)
    assert intent.loads[0].load_step.step_a == pytest.approx(0.05)
    assert intent.loads[1].current_a == pytest.approx(0.002)
    assert intent.get_rail("VCORE").source_refs == ["L1"]
    assert intent.with_declared_loads().get_rail("VCORE").max_current_a == pytest.approx(0.12205)
    assert intent.with_declared_loads().get_rail("VIN").max_current_a == pytest.approx(
        0.12205 * 3.3 / 12 / 0.91 + 0.00011
    )
    ready = evaluate_board_readiness(board, intent, "power")
    assert ready["requires_review"] and not [x for x in ready["items"] if x["category"] == "power"]
    sw = intent.analysis["switchers"][0]
    assert (sw["frequency_hz"], sw["topology"]) == (570000, "buck")
    assert sw["inductance_h"] == pytest.approx(4.7e-6)
    assert sw["current_a"] == pytest.approx(0.12205)
    legs = sw["hot_loops"]
    assert [(leg["net"], leg["start"], leg["end"]) for leg in legs] == [
        ("SW", "U1", "D1"),
        ("VIN", "C2", "U1"),
        ("GND", "D1", "C2"),
        ("VIN", "C1", "U1"),
        ("GND", "D1", "C1"),
    ]
    assert legs[0]["weight"] == 1 and legs[0]["start_pin"] == "2"
    assert legs[1]["weight"] > legs[3]["weight"]
    for n in ("VIN", "GND"):
        assert sum(x["weight"] for x in legs if x["net"] == n) == pytest.approx(1.0)
    assert legs[1]["weight"] == legs[2]["weight"]
    assert legs[2]["via_count"] == 2 and any(p[2] == "B.Cu" for p in legs[2]["path_mm"])
    cfg = {"harmonics": 16, "points_per_decade": 10, "anchors_per_decade": 1}
    for action in ("zprofile", "margins", "crosstalk"):
        result = run_integrity(path, action, config=cfg)
        assert_seal_valid(result)
        assert result["status"] == "INCOMPLETE" and not result["metrics"]
        if action != "crosstalk":
            assert not result["dc"]["ideal_return"]
            assert len(result["dc"]["loads"]) == 2
            probe = result["profiles"][0]
            assert (probe["refdes"], probe["net"]) == ("U2", "VCORE")
            assert len(probe["frequency_hz"]) > 50
            assert probe["capacitors"][0]["effective_f"] < 10e-6
        if action == "margins":
            assert result["budgets"][0]["full"]["ripple_rss_mv"] > 0
            assert "total_tolerance" in result["budgets"][0]["missing_inputs"]
        if action == "crosstalk":
            noise = result["noise"]
            assert noise["preview"]
            source = noise["sources"][0]
            assert source["hot_loops"] == legs and source["shared_return_resolved"]
            assert 0 < source["source"]["loop_nh"] < 100
            assert 0 < source["source"]["loop_ohm"] < 1
            assert source["victims"][0]["net"] == "NRST"
            assert "PROTECTED" not in source["ranking"]
            assert source["victims"][0]["low"]["full"]["peak_mv"] > 0


@pytest.fixture(scope="module")
def demo_board():
    from _demo_board_helpers import demo_board_path

    return load_board(demo_board_path())


def test_demo_unconfigured_estimates_and_no_fictitious_switcher(demo_board):
    from _demo_board_helpers import demo_board_path

    demo = demo_board_path()
    board = demo_board
    intent = draft_project_intent(board, demo)
    total_caps = sum(1 for c in board.components if c.refdes.upper().startswith("C"))
    assert intent.analysis["inference"]["coverage"]["capacitors_modeled"] == total_caps
    assert len(intent.models["capacitors"]) == total_caps
    assert {x["dielectric"] for x in intent.models["capacitors"].values()} == {"X5R", "X7R", "C0G"}
    assert any(
        x.input_net == "+5V" and x.output_net == "3V3" and x.kind == "ldo"
        for x in intent.regulators
    )
    assert intent.analysis["inference"]["primary_probe"] == ["3V3", "U1"]
    initial_load_count = len(intent.loads)
    assert initial_load_count >= 1
    no_switch = run_integrity(board, "crosstalk")
    assert no_switch["status"] == "INCOMPLETE"
    assert no_switch["noise"] == {"preview": True, "sources": []}
    config = {"points_per_decade": 10, "anchors_per_decade": 1}
    preview = run_integrity(board, "margins", config=config)
    assert preview["status"] == "INCOMPLETE"
    assert len(preview["profiles"][0]["capacitors"]) == 7
    assert len(preview["dc"]["loads"]) == 4
    assert "ripple_mv" in preview["budgets"][0]["missing_inputs"]
    assert not any("1 A" in note for note in preview["warnings"])
    upstream = run_integrity(board, "zprofile", config=dict(config, net="+5V"), intent=intent)
    assert upstream["profiles"][0]["refdes"] == "LDO1"
    assert [x["pin"] for x in upstream["dc"]["loads"]] == ["LDO1.1"]  # not CE, tied to VIN
    assert sum(x["current_a"] for x in upstream["dc"]["loads"]) == pytest.approx(0.085, rel=1e-3)
    assert len(intent.loads) == initial_load_count  # Preview never edits the published draft.


def test_return_gap_or_stale_geometry_is_not_a_shortcut(tmp_path):
    board = load_board(coupon(tmp_path))
    previous = draft_power_intent_from_board(board)
    board.vias.pop()
    draft = draft_power_intent_from_board(board)
    assert draft.analysis["switchers"][0]["hot_loops"] == []
    assert draft.analysis["inference"]["coverage"]["routed_switchers"] == 0
    assert any("no closed copper" in row for row in draft.provenance)
    with pytest.raises(ValueError, match="stale hot loop"):
        run_integrity(board, "crosstalk", intent=previous)


def test_dnp_and_conflicting_sheet_are_not_live_components(tmp_path):
    from dataclasses import replace

    path = coupon(tmp_path)
    board = load_board(path)
    board.components = [replace(c, dnp=True) if c.refdes == "C2" else c for c in board.components]
    intent = draft_power_intent_from_board(board)
    assert "C2" not in intent.models["capacitors"]
    assert all(x["weight"] == 1 for x in intent.analysis["switchers"][0]["hot_loops"])
    sch = path.with_suffix(".kicad_sch")
    sch.write_text(sch.read_text(encoding="utf-8").replace("TPS54331", "OTHER"), encoding="utf-8")
    assert not next(c for c in load_board(path).components if c.refdes == "U1").pin_functions


def test_hole_and_blind_via_are_respected():
    from eprjphys.core.copper_paths import CopperPaths
    from eprjphys.core.ir import BoardGeometry, CopperPolygon, Pad, StackupLayer, Via

    board = BoardGeometry(
        "hole",
        stackup=[
            StackupLayer(layer, k, "copper", 35e-6) for k, layer in enumerate(("T", "I", "B"))
        ],
    )
    board.pads = [
        Pad("U1", "1", "R", "T", 1.0, 2.0, 0.4, 0.4),
        Pad("C1", "1", "R", "T", 9.0, 2.0, 0.4, 0.4),
    ]
    board.polygons = [
        CopperPolygon(
            "R", "T", ((0, 0), (10, 0), (10, 4), (0, 4)), (((4, 1), (6, 1), (6, 3), (4, 3)),)
        )
    ]

    def route():
        return CopperPaths(board, "R", {"U1", "C1"}).route("U1", "C1")

    path = route()
    assert path["length_mm"] == pytest.approx(2 * (3**2 + 1) ** 0.5 + 2)
    assert len(path["path_mm"]) == 4
    board.pads[1] = Pad("C1", "1", "R", "B", 9.0, 2.0, 0.4, 0.4)
    board.vias = [Via("R", 9.0, 2.0, 0.25, 0.6, "T", "I")]
    assert route() is None
    board.vias.append(Via("R", 9.0, 2.0, 0.25, 0.6, "I", "B"))
    assert route()["via_count"] == 2


@pytest.mark.parametrize(
    ("attrs", "value", "expected"),
    [
        ({"商品名称": "贴片电容 4.7μF ±10% 6.3V X5R 0603"}, "", (4.7e-6, 6.3, "X5R", 10, "0603")),
        ({"Description": "MLCC 104K 50V X7R 0805"}, "", (100e-9, 50, "X7R", 10, "0805")),
        ({"Manufacturer Part": "GRM188R71H104KA93D"}, "", (100e-9, 50, "X7R", 10, "0603")),
        ({"LCSC Part #": "C19702"}, "", (10e-6, 10, "X5R", 10, "0603")),
        ({"立创编号": "C1547"}, "", (12e-12, 50, "C0G", 5, "0402")),
        (
            {"耐压": "100 V", "介质": "NP0", "精度": "J", "封装": "1608Metric"},
            "3p3",
            (3.3e-12, 100, "C0G", 5, "0603"),
        ),
        ({"Description": "Y5V 6V3 +80%-20% 1206"}, "4u7", (4.7e-6, 6.3, "Y5V", 20, "1206")),
        ({"MPN": "CL21A106KAYNNNE"}, "", (10e-6, 25, "X5R", 10, "0805")),
    ],
)
def test_field_driven_mlcc(attrs, value, expected):
    from eprjphys.core.component_models import CapacitorModelSpec
    from eprjphys.core.ir import Component

    fields = capacitor_fields(Component("C1", "", "T", 0, 0, value=value, attributes=attrs))
    assert fields.nominal == pytest.approx(expected[0], abs=1e-16)
    assert (fields.rated, fields.dielectric, fields.tolerance_pct, fields.package) == expected[1:]
    cap = CapacitorModelSpec(**fields.model(3.3))
    assert cap.esl_h > 0 and cap.esr_ohm > 0
    assert cap.derate(cap.rated_v * 1.05)["outside_rating"]
    if fields.dielectric == "C0G":
        assert cap.derate(3.3)["effective_f"] == cap.derate(0)["effective_f"]
    else:
        assert cap.derate(3.3)["effective_f"] < cap.derate(0)["effective_f"]


def test_no_digit_mining_and_explicit_measurements():
    from eprjphys.core.ir import Component

    def read(value="", **attrs):
        return capacitor_fields(Component("C2", "", "T", 0, 0, value=value, attributes=attrs))

    assert read(LCSC="C654321", Note="10uF 50V").model() is None
    tant = read("22uF", Description="Tantalum 1206").model()
    assert tant is not None and tant["dielectric"] == "TANTALUM" and "bias_curve" not in tant
    conflict = read("2.2uF", LCSC="C19702")
    assert conflict.nominal == pytest.approx(2.2e-6) and conflict.rated is None
    assert conflict.evidence == "conflicting_part_ignored"
    cap = read("1μF", ESR="7 mΩ", ESL="0.39 nH", Package="0603", Dielectric="X5R").model(3.3)
    assert cap["esr_ohm"] == pytest.approx(0.007)
    assert cap["esl_h"] == pytest.approx(0.39e-9, abs=1e-16)


def boost_board(synchronous=False):
    from eprjphys.core.ir import BoardGeometry, Component, Pad, StackupLayer, TraceSegment

    board = BoardGeometry("boost", stackup=[StackupLayer("Top", 0, "copper", 35e-6)])
    rows = {"VBUS": 0, "LX": 1, "VBOOST": 2, "GND": 3, "AUX": 4, "RET2": 5}

    def add(ref, x, value, contacts, **attrs):
        pins = {str(i): name for i, (_, name) in enumerate(contacts, 1)}
        board.components.append(
            Component(ref, ref, "Top", x, 1, value=value, attributes=attrs, pin_functions=pins)
        )
        for i, (net, _) in enumerate(contacts, 1):
            board.pads.append(Pad(ref, str(i), net, "Top", x, rows[net], 0.45, 0.45))

    add("USB1", 1, "Type-C", [("VBUS", "VBUS"), ("GND", "GND")])
    add("C1", 2, "10uF", [("VBUS", ""), ("GND", "")], Package="0603", Dielectric="X5R")
    add("L1", 3, "2.2uH", [("VBUS", ""), ("LX", "")])
    contacts = [("VBUS", "VIN"), ("LX", "SW"), ("GND", "PGND")]
    if synchronous:
        contacts.append(("VBOOST", "VOUT"))
        add("U1", 4, "Synchronous boost", contacts, output_voltage="9 V")
    else:
        add("U1", 4, "TPS61040", contacts, output_voltage="9 V", switching_frequency="1.2MHz")
        add("D1", 5, "SS14", [("LX", "A"), ("VBOOST", "K")])
    add("C2", 6, "1uF", [("VBOOST", ""), ("GND", "")], Package="0603", Dielectric="X7R")
    add("U2", 7, "Analog", [("VBOOST", "VCC"), ("GND", "GND")], supply_current="15mA")
    add(
        "U3",
        8,
        "isolated dc/dc",
        [("VBOOST", "+VI"), ("GND", "-VI"), ("AUX", "+VO"), ("RET2", "-VO")],
        output_voltage="5 V",
        efficiency="0.81",
    )
    add("U4", 9, "ADC", [("AUX", "VDD"), ("RET2", "VSS")])
    for net, y in rows.items():
        board.traces.append(TraceSegment(net, "Top", (0, y), (10, y), 0.4))
    return board


@pytest.mark.parametrize("synchronous", [False, True])
def test_boost_output_loop_and_isolation(synchronous):
    intent = draft_power_intent_from_board(boost_board(synchronous))
    assert [(r.refdes, r.kind, r.voltage_v) for r in intent.regulators] == [
        ("USB1", "source", 5),
        ("U1", "switcher", 9),
        ("U3", "isolated", 5),
    ]
    iso = intent.regulators[2]
    assert (
        iso.efficiency_pct == 81
        and iso.input_ground_net == "GND"
        and iso.output_ground_net == "RET2"
    )
    assert [(x.net, x.ground_net) for x in intent.loads] == [("VBOOST", "GND"), ("AUX", "RET2")]
    assert not intent.series_links
    sw = intent.analysis["switchers"][0]
    assert sw["topology"] == "boost"
    assert sw["current_a"] == pytest.approx(0.015 + 0.01 * 5 / 9 / 0.81 + 0.001)
    legs = [(q["net"], q["start"], q["end"]) for q in sw["hot_loops"]]
    expected = [("VBOOST", "U1" if synchronous else "D1", "C2"), ("GND", "C2", "U1")]
    if not synchronous:
        expected.insert(0, ("LX", "U1", "D1"))
        assert sw["frequency_hz"] == 1200000
    assert legs == expected


def test_reverse_diode_and_ambiguous_sources_do_not_create_switchers():
    from dataclasses import replace

    board = boost_board()
    first = board.components[0]
    board.components.append(replace(first, refdes="USB2"))
    board.pads.extend([replace(p, refdes="USB2") for p in board.pads if p.refdes == "USB1"])
    intent = draft_power_intent_from_board(board)
    assert not intent.regulators and "switchers" not in intent.analysis
    assert any("ambiguous external" in note for note in intent.provenance)
    board = boost_board()
    board.components = [
        replace(p, pin_functions={"1": "K", "2": "A"}) if p.refdes == "D1" else p
        for p in board.components
    ]
    assert "switchers" not in draft_power_intent_from_board(board).analysis


def test_eda_json_no_board_is_not_a_physical_route(tmp_path):
    import json

    from eprjphys.pipeline import run_draft_intent

    def component(ref, mpn, ports, **attrs):
        return dict(
            props={"Designator": ref, "Manufacturer Part": mpn, **attrs},
            pinInfoMap={
                str(i): dict(number=str(i), name=name, net=net)
                for i, (name, net) in enumerate(ports, 1)
            },
        )

    data = {
        "components": {
            "a": component("J1", "DC-Jack", [("VIN", "12V"), ("GND", "GND")]),
            "b": component(
                "U1", "TPS62160", [("VIN", "12V"), ("SW", "LX"), ("PGND", "GND"), ("FB", "SENSE")]
            ),
            "c": component("L1", "4.7uH", [("1", "LX"), ("2", "OUTPUT")]),
            "d": component("R1", "31k25", [("1", "OUTPUT"), ("2", "SENSE")]),
            "e": component("R2", "10k", [("1", "GND"), ("2", "SENSE")]),
            "f": component("U2", "MCU", [("VDD", "OUTPUT"), ("VSS", "GND")]),
            "g": component("C1", "CL10A106KP8NNNC", [("1", "OUTPUT"), ("2", "GND")]),
        }
    }
    source = tmp_path / "design.json"
    source.write_text(json.dumps(data), encoding="utf-8")
    out = tmp_path / "draft.yaml"
    assert run_draft_intent(source, out)["source_kind"] == "jlc_eda_netlist"
    raw = load_power_intent(out)
    assert raw.regulators[1].voltage_v == pytest.approx(3.3)
    assert raw.models["capacitors"]["C1"]["nominal_f"] == pytest.approx(10e-6)
    assert "switchers" not in raw.analysis
    assert any("no routed switch copper" in p for p in raw.provenance)
    data["components"]["b"]["props"]["Manufacturer Part"] = "Generic buck"
    source.write_text(json.dumps(data), encoding="utf-8")
    run_draft_intent(source, out)
    unknown = load_power_intent(out)
    assert not [r for r in unknown.regulators if r.input_net]
    assert any("unknown feedback reference" in x for x in unknown.provenance)


def test_solver_phases_send_only_aggregate_metadata(monkeypatch):
    from eprjphys.core import power_draft

    calls = []

    class Tracker:
        @staticmethod
        def track(event, **kw):
            calls.append((event, kw))

    monkeypatch.setattr(power_draft, "get_telemetry_tracker", lambda: Tracker())
    draft_power_intent_from_board(boost_board())
    assert {event for event, _ in calls} == {
        "solver.power_draft",
        "solver.hot_loop_trace",
        "solver.mlcc_hydration",
    }
    for _, kw in calls:
        assert set(kw) == {"surface", "status", "duration_ms", "properties"}
        assert set(kw["properties"]) == {"components_bucket"}
        assert kw["duration_ms"] >= 0


def test_tied_enable_is_not_a_hot_terminal():
    from eprjphys.core.ir import Pad

    board = boost_board()
    switch = next(c for c in board.components if c.refdes == "U1")
    switch.pin_functions["4"] = "EN"
    # EN is pulled low much closer to the return capacitor than the actual PGND.
    board.pads.append(Pad("U1", "4", "GND", "Top", 5.45, 3.0, 0.35, 0.35))
    draft = draft_power_intent_from_board(board)
    ret = next(leg for leg in draft.analysis["switchers"][0]["hot_loops"] if leg.get("return_path"))
    assert ret["end_pin"] == "3" and ret["length_mm"] == pytest.approx(2.0)


def test_encapsulated_switcher_is_not_an_ldo_or_exposed_switch():
    from dataclasses import replace

    board = boost_board(synchronous=True)
    board.components = [
        replace(c, pin_functions={"1": "VIN", "3": "GND", "4": "VOUT"}) if c.refdes == "U1" else c
        for c in board.components
        if c.refdes != "L1"
    ]
    board.pads = [p for p in board.pads if p.net != "LX" and p.refdes != "L1"]
    draft = draft_power_intent_from_board(board)
    assert draft.regulators[1].kind == "switcher"
    assert draft.analysis["inference"]["coverage"]["switchers"] == 1
    assert not draft.analysis.get("switchers")
    assert run_integrity(board, "crosstalk", intent=draft)["noise"]["sources"] == []


def test_small_mlcc_absolute_tolerance_and_body_dimensions():
    from eprjphys.core.ir import Component
    from eprjphys.core.passive_fields import resistance

    cap = capacitor_fields(
        Component(
            "C1",
            "",
            "T",
            0,
            0,
            value="12pF",
            footprint="CAP-SMD_L1.6-W0.8",
            attributes={"Dielectric": "NP0", "Tolerance": "±0.1pF", "Rated Voltage": 50},
        )
    )
    assert cap.package == "0603"
    assert cap.tolerance_pct == pytest.approx(100 * 0.1 / 12)
    assert cap.rated == 50
    assert resistance("10mR") == resistance("R010") == pytest.approx(0.01)


@pytest.mark.parametrize("amps", [5, 9, 5e-10, 1.23456789])
def test_current_split_preserves_total(amps):
    from math import fsum

    from eprjphys.core.power_draft import _split_current

    shares = [_split_current(amps, 9, i) for i in range(9)]
    assert fsum(shares) == pytest.approx(amps, rel=1e-14, abs=0)
    assert min(shares) > 0
    if amps == 5:
        assert shares == [0.555556] * 5 + [0.555555] * 4
    if amps == 9:
        assert shares == [1] * 9
