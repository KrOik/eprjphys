"""Fast unit and UI-contract tests for board topology extraction."""

from __future__ import annotations

import json
import re
import runpy
import shutil
import subprocess
from dataclasses import replace
from html.parser import HTMLParser
from pathlib import Path

import pytest

from eprjphys.adapters.jlc_schematic import extract_pinout_from_eda_netlist, extract_project_pinout
from eprjphys.adapters.topology import (
    load_project_topology,
    merge_device_attributes,
    topology_sources,
)
from eprjphys.core.intent import PowerIntent, PowerRailIntent
from eprjphys.core.ir import BoardGeometry, NetInfo, Pad
from eprjphys.core.pinout import PinRecord, build_project_pin_netlist
from eprjphys.core.topology import extract_board_topology, query_topology_paths, topology_view
from eprjphys.core.topology_parts import bus_group, signal_bus, signal_groups
from test_schematic_pinout import _sample_eda_netlist
from test_whatif_and_kicad import KICAD_2LAYER

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "tests/fixtures/public"


def check_graph(t):
    assert t.schema_version == "eprjphys/topology/v1"
    refs = {n.refdes for n in t.nodes}
    stages = {s.rail_net: s for s in t.power_tree}
    for stage in stages.values():
        assert stage.depth == (
            stages[stage.parent_rail_net].depth + 1 if stage.parent_rail_net else 0
        )
    for e in t.edges:
        assert e.source_ref in refs and e.target_ref in refs and e.source_ref != e.target_ref
        if e.domain != "power":
            assert not any(t.net_directory[n]["net_class"] in {"ground", "power"} for n in e.nets)
        assert e.component_counts["total_passive"] == len(
            {x.refdes for x in e.series_components + e.shunt_components}
        )
    for p in t.data_paths:
        assert len(set(p.node_chain)) == len(p.node_chain) == len(p.hops) + 1
        assert len(set(p.all_refs)) == p.counts["total_components"]
        assert set(p.all_refs) == set(p.core_refs + p.series_refs + p.shunt_refs)
    assert not any(
        re.fullmatch(r"(?:[a-f0-9]{16}){1,2}", v, re.I)
        for n in t.nodes
        for v in (n.value, n.footprint, n.symbol)
    )


def _circuit(components):
    return build_project_pin_netlist(
        [
            PinRecord(ref, str(i), name, net=net)
            for ref, pins in components.items()
            for i, (name, net) in enumerate(pins, 1)
        ],
        project_name="indicators",
        source_kind="jlc_epro2_schematic",
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "name", ["mini_2layer.epro2", "mini_4layer.eprj3", "mini_4layer.eprj3/PCB/board.epcb2"]
)
def test_public_geometry_fallback(name):
    t = load_project_topology(PUBLIC / name)
    assert t.source_kind == "pcb_pad_fallback"
    assert len(t.power_tree) == 2
    assert t.to_canonical_dict() == load_project_topology(PUBLIC / name).to_canonical_dict()
    check_graph(t)
    if name == "mini_2layer.epro2":
        assert t.power_tree[0].decoupling_cap_refs == ("C1",)
        assert t.power_tree[1].inductor_or_bead_refs == ("L1",)
    else:
        assert not query_topology_paths(t, "J1", "U1")
        assert query_topology_paths(t, "J1", "U1", include_power_in_query=True)
        assert not topology_view(t, domain="data").edges


@pytest.mark.unit
def test_kicad_pair_and_standalone(tmp_path):
    pcb = tmp_path / "design.kicad_pcb"
    pcb.write_text(KICAD_2LAYER, encoding="utf-8")
    project = pcb.with_suffix(".kicad_pro")
    project.write_text("{}", encoding="utf-8")
    for src in (pcb, project, pcb.read_bytes()):
        pins = extract_project_pinout(src, filename=pcb.name)
        assert pins.source_kind == "pcb_pad_fallback"
        assert {p.net for p in pins.iter_pins()} == {"GND", "VCC_3V3"}
    assert load_project_topology(project).power_tree[0].rail_net == "VCC_3V3"


@pytest.mark.unit
def test_intent_and_reversed_supply():
    pins, board = topology_sources(PUBLIC / "mini_4layer.eprj3")
    orig = extract_board_topology(pins, board).edges[0]
    rail = PowerRailIntent(
        net=orig.label,
        nominal_voltage_v=2.9,
        confirmed=True,
        source_refs=[orig.target_ref],
        load_refs=[orig.source_ref],
    )
    topo = extract_board_topology(pins, board, PowerIntent(rails=[rail]))
    assert topo.edges[0].source_ref == orig.target_ref
    assert next(s for s in topo.power_tree if s.rail_net == rail.net).nominal_voltage_v == 2.9


@pytest.mark.unit
def test_decoupling_uses_placed_centers_and_keeps_schematic_candidates_separate():
    pins, board = topology_sources(PUBLIC / "mini_4layer.eprj3")

    def nearby(radius):
        graph = extract_board_topology(pins, board, decap_proximity_mm=radius)
        assert graph.decap_proximity_mm == radius
        assert graph.power_tree == default.power_tree  # Rail membership is independent of distance.
        return {n.refdes: n.local_decoupling_refs for n in graph.nodes}

    default = extract_board_topology(pins, board)
    assert default.decap_proximity_mm == 10
    assert nearby(5.079) == {"J1": (), "U1": ()}
    assert nearby(5.08) == {"J1": (), "U1": ("C1",)}
    assert nearby(7.62) == {"J1": ("C1",), "U1": ("C1",)}
    for invalid in (0.49, 100.01, -1, False, True, "5", float("nan"), float("inf")):
        with pytest.raises(ValueError, match="decap_proximity_mm"):
            extract_board_topology(pins, board, decap_proximity_mm=invalid)

    schematic = build_project_pin_netlist(
        [
            PinRecord("U1", "1", "VCC", net="+3V3", page_title="Power"),
            PinRecord("U1", "2", "GND", net="GND", page_title="Power"),
            PinRecord("C1", "1", "1", net="+3V3", page_title="Power"),
            PinRecord("C1", "2", "2", net="GND", page_title="Power"),
        ],
        project_name="unplaced",
        source_kind="jlc_epro2_schematic",
    )
    node = extract_board_topology(schematic, decap_proximity_mm=100).nodes[0]
    assert node.refdes == "U1"
    assert node.local_decoupling_refs == ()
    assert node.same_page_decoupling_refs == ("C1",)


@pytest.mark.unit
def test_live_device_properties_and_category_provenance():
    netlist = _sample_eda_netlist()
    props = netlist["components"]["u10"]["props"]
    original = extract_pinout_from_eda_netlist(netlist)
    props.update(
        {
            "Manufacturer Part": "ESP32-S3",
            "Category": "微控制器",
            "Supplier Part": "C123456",
            "JLCPCB Part Class": "Extended Part",
            "PrivateNotes": "ignored",
        }
    )
    updated = extract_pinout_from_eda_netlist(netlist)
    assert original.content_hash != updated.content_hash
    t = extract_board_topology(updated)
    u = next(n for n in t.nodes if n.refdes == "U10")
    assert (u.category_zh, u.model, u.supplier_part) == ("微控制器", "ESP32-S3", "C123456")
    assert u.category_source == "catalog"
    assert "ignored" not in json.dumps(t.to_canonical_dict())


@pytest.mark.unit
@pytest.mark.parametrize(
    ("a", "b", "pin", "expected"),
    [
        ("CANH", "CANH", "TX", "CAN"),
        ("CAN1_RX_M1", "CAN1_RX_M1", "RX", "CAN1"),
        ("PA9/USART0_TX", "PA9/USART0_TX", "TX", "UART0"),
        ("D+", "D+", "DP", "USB"),
        ("UD-_DOWN", "UD-_DOWN", "DN", "USB"),
        ("GMAC0_TXD2", "$7N1346", "TXD2", "GMAC0"),
        ("$37N1465", "PCIE20_0_TXN", "TX", "PCIE20"),
        ("DP1_AUXN", "DP_AUX_N", "DP", "DisplayPort"),
        ("TYPEC0_SSRX1N", "SSRX_1N", "RX", "USB SS"),
        ("USB30_SSTXP", "USB30_SSTXP", "TX", "USB SS"),
        ("USB1_SBU2", "USB1_SBU2", "SBU2", "USB-C SBU"),
    ],
)
def test_signal_filters_use_both_sides_of_series_part(a, b, pin, expected):
    label = signal_bus(a, b, bus_group(a, pin, {}), bus_group(b, "", {}))
    assert label == expected
    assert ("D+/D-" in signal_groups(label, (a, b), {})) == (expected == "USB")


@pytest.mark.unit
@pytest.mark.parametrize("high_side", [True, False])
def test_power_led_is_a_load_with_either_resistor_placement(high_side):
    rail, junction = "+3V3", "$2N2252"
    pins = _circuit(
        {
            "J1": [("1", rail), ("2", "GND")],
            "LED3": [
                ("A", junction if high_side else rail),
                ("K", "GND" if high_side else junction),
            ],
            "R1": [("1", junction), ("2", rail if high_side else "GND")],
            "U1": [("VCC", rail), ("PA9/USART1_TX", "UART1_TX"), ("GND", "GND")],
            "LED4": [("A", "$1N42"), ("K", "GND")],
            "R2": [("1", "$1N42"), ("2", "UART1_TX")],
        }
    )
    t = extract_board_topology(pins)
    check_graph(t)
    nodes = {n.refdes: n for n in t.nodes}
    lamp = nodes["LED3"]
    assert lamp.category_zh == "电源指示灯"
    assert {p.direction for p in lamp.power_ports} == {"power_in", "ground"}
    assert not (lamp.input_ports or lamp.output_ports or lamp.bidir_ports)
    assert t.net_directory[junction]["net_class"] == "auto_net"
    assert "LED3" in t.power_tree[0].load_refs
    (feed,) = [e for e in t.edges if "LED3" in {e.source_ref, e.target_ref}]
    assert (feed.domain, feed.source_ref, feed.label) == ("power", "J1", rail)
    assert feed.pin_pairs[0]["target_net"] == (junction if high_side else rail)
    assert [r.refdes for r in feed.series_components] == (["R1"] if high_side else [])
    assert not query_topology_paths(t, "U1", "LED3", domain="data")
    (serial,) = [e for e in t.edges if "UART" in e.signal_groups]
    assert (serial.source_ref, serial.target_ref, serial.label) == ("U1", "LED4", "UART1")
    assert serial.direction == "forward" and nodes["LED4"].category_zh == "指示灯"


@pytest.mark.unit
def test_mux_control_lines_and_pmic_pullups_do_not_join_buses():
    pins = _circuit(
        {
            "U1": [
                ("PL7/S-JTAG-DI", "STATUS-LED"),
                ("PA8USART1_CKTIM1_CH1MCO", "FLA_CS"),
                ("PF4/SDC0-D3/UART0-RX", "SDC0-D3"),
                ("GPIO2", "PG_3V3"),
                ("GPIO3", "PCIE_CLKREQN"),
                ("GPIO4", "MIPI_CSI_PWREN_H"),
            ],
            "U2": [("ALDO3", "ALDO3"), ("ALDOIN", "VIN"), ("GND", "GND")],
            "LED1": [("A", "$1N42"), ("K", "GND")],
            "R1": [("1", "STATUS-LED"), ("2", "$1N42")],
            "R2": [("1", "FLA_CS"), ("2", "ALDO3")],
            "R3": [("1", "SDC0-D3"), ("2", "ALDO3")],
            "U3": [("CS#", "FLA_CS"), ("VCC", "ALDO3"), ("GND", "GND")],
            "J1": [
                ("1", "SDC0-D3"),
                ("2", "PG_3V3"),
                ("3", "PCIE_CLKREQN"),
                ("4", "MIPI_CSI_PWREN_H"),
            ],
        }
    )
    board = BoardGeometry("control", nets={"PG_3V3": NetInfo("PG_3V3", is_power=True)})
    topo = extract_board_topology(pins, board)
    data = {e.label: e for e in topo.edges if e.domain == "data"}
    assert set(data) == {
        "STATUS-LED",
        "FLA_CS",
        "SDMMC0",
        "PG_3V3",
        "PCIE_CLKREQN",
        "MIPI_CSI_PWREN_H",
    }
    assert data["STATUS-LED"].target_ref == "LED1"
    assert {x.refdes for x in data["FLA_CS"].shunt_components} == {"R2"}
    assert all("ALDO3" not in e.nets for e in data.values())
    assert next(s for s in topo.power_tree if s.rail_net == "ALDO3").feeder_ref == "U2"
    assert not topo.clock_tree
    intent = PowerIntent(rails=[PowerRailIntent(net="PG_3V3", confirmed=True)])
    assert (
        extract_board_topology(pins, board, intent).net_directory["PG_3V3"]["net_class"] == "power"
    )


@pytest.mark.unit
def test_renumbered_controller_requires_unique_pin_correspondence():
    pins = _circuit({"U1": [(s, s) for s in ("GPIO1", "GPIO2", "GPIO3", "GPIO4", "GND")]})
    pads = [Pad("U2", p.pin_number, p.net, "Top", 0, 0, 1, 1) for p in pins.iter_pins()]
    board = BoardGeometry("renumbered", pads=pads)
    t = extract_board_topology(pins, board)
    assert [n.refdes for n in t.nodes] == ["U2"] and not t.edges
    board.pads.extend(Pad("U3", p.pin, p.net, "Top", 0, 0, 1, 1) for p in pads[:])
    assert {n.refdes for n in extract_board_topology(pins, board).nodes} == {"U1", "U2", "U3"}


@pytest.mark.unit
def test_shared_led_pull_down_still_has_a_signal_driver():
    pins = _circuit(
        {
            "LED3": [("A", "+3V3"), ("K", "STATUS_LED")],
            "R1": [("1", "STATUS_LED"), ("2", "GND")],
            "U1": [("PA9/USART1_TX", "STATUS_LED"), ("GND", "GND")],
        }
    )
    t = extract_board_topology(pins)
    lamp = next(n for n in t.nodes if n.refdes == "LED3")
    assert lamp.category_zh == "指示灯" and lamp.input_ports[0].net == "STATUS_LED"
    (edge,) = t.edges
    assert (edge.source_ref, edge.target_ref, edge.label) == ("U1", "LED3", "STATUS_LED")
    assert edge.shunt_components[0].refdes == "R1"


@pytest.mark.unit
def test_sparse_live_power_pin_recovery_and_zero_ohm_feed():
    rows = [
        PinRecord("U4", "1", "V_IN", net="+5V"),
        PinRecord("U4", "2", "V_OUT", net="+3V3"),
        PinRecord("U4", "3", "GND", net="GND"),
        PinRecord("R1", "1", net="+3V3", value="0R"),
        PinRecord("R1", "2", net="AVDD", value="0R"),
        PinRecord("U1", "1", "VDD", net="AVDD"),
        PinRecord("U1", "2", "EN", net="+3V3"),
        PinRecord("U1", "3", "GND", net="GND"),
    ]

    def netlist(records):
        return build_project_pin_netlist(
            records, project_name="test", source_kind="jlc_eda_netlist"
        )

    saved = netlist(rows)
    live = [replace(p, pin_name="") if p.designator == "U4" else p for p in rows]
    topology = extract_board_topology(merge_device_attributes(netlist(live), saved))
    rails = {s.rail_net: s for s in topology.power_tree}
    assert rails["+3V3"].feeder_ref == "U4"
    assert "U1" not in rails["+3V3"].load_refs
    assert rails["AVDD"].parent_rail_net == "+3V3"
    assert rails["AVDD"].load_refs == ("U1",)
    live[1] = replace(live[1], net="OTHER")
    stale = merge_device_attributes(netlist(live), saved)
    assert not any(p.pin_name for c in stale.components if c.designator == "U4" for p in c.pins)


@pytest.mark.node
@pytest.mark.ui_contract
def test_topology_canvas_layout():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for canvas layout checks")
    t = load_project_topology(PUBLIC / "mini_4layer.eprj3")
    script = ROOT / "jlc-extension/iframe/src/js/topology_layout.js"
    checks = r"""
const assert = require('node:assert/strict');
const data = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const {nodes,edges} = data, route = data.data_paths[0]?.hops || [];
const onPath = new Set(route.flatMap(e => [e.source_ref,e.target_ref]));
for (const vertical of [false,true]) {
  for (const group of [false,true]) {
    const opts = {vertical,group,route};
    const {boxes,wires,width,height} = topologyLayout(nodes,edges,opts);
    assert.equal(boxes.reduce((n,b) => n+b.members.length,0),nodes.length);
    assert.equal(new Set(boxes.map(b => [b.x,b.y].join(':'))).size,boxes.length);
    assert.ok(boxes.every(b => b.x>=0 && b.y>=0 && b.x+b.w<=width && b.y+b.h<=height));
    for (const b of boxes.filter(b => b.members.length>1)) {
      assert.ok(b.members.every(n => !onPath.has(n.refdes)));
      const expanded = new Set([b.n.category_zh]);
      const open = topologyLayout(nodes,edges,{...opts,expanded});
      assert.ok(open.boxes.length>boxes.length);
    }
    if (!group) assert.equal(wires.flatMap(w => w.edges).length,edges.length);
    for (const w of wires) {
      for (let i=1;i<w.points.length;i++) {
        const [x,y] = w.points[i-1], [u,v] = w.points[i];
        assert.ok(x===u || y===v);
        for (const b of boxes) {
          assert.ok(Math.max(x,u)<=b.x || Math.min(x,u)>=b.x+b.w ||
                    Math.max(y,v)<=b.y || Math.min(y,v)>=b.y+b.h);
        }
      }
      if (w.onRoute) assert.equal(w.points.length,2);
      if (w.junctions?.length) assert.ok(w.net && w.out.wires.every(o => o.net===w.net));
      if (!group && w.bus) {
        const detail = topologyBusLayout(w);
        assert.equal(detail.wires.length,w.edges.flatMap(e => e.pin_pairs).length);
        assert.ok(detail.wires.every(line => line.label && line.points[0][1]===line.points[1][1]));
      }
    }
  }
}
"""
    subprocess.run(
        [node, "-e", script.read_text(encoding="utf-8") + checks],
        input=json.dumps(t.to_canonical_dict()),
        encoding="utf-8",
        check=True,
    )


@pytest.mark.node
@pytest.mark.ui_contract
def test_topology_styles_are_isolated_from_solver_rules_and_presets():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for design rule checks")
    js = ROOT / "jlc-extension/iframe/src/js"
    setup = """
const assert = require('node:assert/strict');
const store = new Map();
const window = {localStorage:{getItem:k => store.get(k), setItem:(k,v) => store.set(k,v)}};
const events = [];
const Bus = {emit(...args){events.push(args)}}, state = {};
const elements = {
  rulesModalBackdrop: {classList:{remove(){}}},
  rulesPresetSelect: {value:'standard_1oz'},
};
const $ = id => elements[id] || null, showBanner = () => {};
const ManifestRulesEditor = {gateLabel:'Gates',saveManifestIfDirty(){},saveIntentIfDirty(){}};
"""
    checks = """
(async () => {
const s = TopologyStyles;
const initial = JSON.stringify(s.presets), overrides = buildRuleOverridesPayload();
const draft = draftDesignRules.topologyStyle;
assert.equal(s.selected(draft), s.standard);
assert.deepEqual(Object.values(s.standard.lines).map(s.dash), [[],[8,4],[2,3]]);
assert.equal(s.border(s.standard.cards.io,false),'--border-control-hi');
assert.equal(s.border(s.standard.cards.chip,true),'--series-5');
assert.equal(s.contrast('#161616'),'white');
assert.equal(s.contrast('#F1F1F1'),'black');
for (const [i,p] of s.presets.entries()) {
  const copy = s.normalize({active:-i});
  assert.equal(s.selected(copy),p);
  s.editable(copy).cards.io.shape = 'none';
  assert.notEqual(s.selected(copy),p);
}
const edit = s.editable(draft);
edit.cards.io.shape = 'dot';
edit.cards.io.badge = '#9876AB';
edit.cards.io.border = 'badge';
edit.lines.data.pattern = 'dashdot';
edit.lines.data.width = 3;
assert.equal(s.border(edit.cards.io,false),'#9876AB');
assert.match(s.sample(edit.lines.data,20),/8 3 2 3/);
assert.equal(s.selected(getActiveDesignRules().topologyStyle), s.standard);
assert.ok(s.copy(draft,'夜间'));
assert.ok(!s.copy(draft,'夜间') && !s.copy(draft,'默认样式'));
s.editable(draft).cards.io.shape = 'square';
assert.equal(edit.cards.io.shape,'dot');
await applyDraftDesignRules(false);
assert.equal(getActiveDesignRules().rulerUnit,'mm');
draftDesignRules.rulerUnit = 'mil';
await applyDraftDesignRules(false);
assert.ok(events.some(([name,unit]) => name === 'pcb-ruler-unit' && unit === 'mil'));
assert.equal(loadStoredDesignRules().rulerUnit,'mil');
assert.equal(getActiveDesignRules().unit,'mm');
assert.ok(!state.rulesDirty);
assert.deepEqual(buildRuleOverridesPayload(), overrides);
assert.deepEqual(loadStoredDesignRules().topologyStyle,draft);
s.editable(draft).cards.io.shape = 'none';
closeDesignRulesModal();
assert.equal(s.current.cards.io.shape,'square');
changePhysicalPreset(DESIGN_RULE_PRESETS.high_current_2oz);
assert.equal(draftDesignRules.rulerUnit,'mil');
assert.equal(draftDesignRules.topologyStyle,draft);
assert.equal(JSON.stringify(s.presets),initial);
store.set(DESIGN_RULES_STORAGE_KEY,JSON.stringify({dropWarnPct:7}));
assert.equal(loadStoredDesignRules().dropWarnPct,7);
assert.equal(s.selected(loadStoredDesignRules().topologyStyle),s.standard);
const bad = s.normalize({active:2,profiles:[null,{name:'X',
  cards:{io:{border:'url(bad)',shape:'constructor',badge:'#12345x'}},
  lines:{clock:{color:'var(--unknown)',width:1000,pattern:'__proto__'}}}]});
assert.deepEqual(s.selected(bad).cards.io,s.standard.cards.io);
assert.deepEqual(s.selected(bad).lines.clock,s.standard.lines.clock);
})().catch(err => { console.error(err); process.exitCode = 1; });
"""
    subprocess.run(
        [node, "-"],
        input=setup
        + (js / "topology_styles.js").read_text(encoding="utf-8")
        + (js / "rules_config.js").read_text(encoding="utf-8")
        + checks,
        encoding="utf-8",
        check=True,
    )


@pytest.mark.node
@pytest.mark.ui_contract
def test_canvas_selected_label_follows_pin_pairs_not_layout_side():
    if not (node := shutil.which("node")):
        pytest.skip("Node is required for card labels")
    source = ROOT / "jlc-extension/iframe/src/js/topology_graph.js"
    checks = """
const assert = require('node:assert/strict');
const n = {refdes:'LED3',category_zh:'电源指示灯',input_ports:[],output_ports:[],bidir_ports:[],
  power_ports:[{pin_number:'1',net:'+3V3',direction:'power_in'},
    {pin_number:'2',net:'$2N2252',direction:'ground'}]};
const edge = {edge_id:'tx',label:'UART',source_ref:'U1',target_ref:'J1',
  pin_pairs:[{source_pin:'3',target_pin:'1'}]};
const box = {n,incoming:[{edges:[edge]}],outgoing:[]};
assert.deepEqual(topologyPortColumns(box,new Set(['tx'])),[
  {title:'受电 1',name:'+3V3'}, {title:'回流 1',name:'$2N2252'}]);
box.n = {...n,refdes:'U1',category_zh:'微控制器',output_ports:[{pin_number:'3',net:'TX'}]};
assert.deepEqual(topologyPortColumns(box,new Set(['tx'])),[
  {title:'入 1',name:'+3V3'}, {title:'出/双 1',name:'UART'}]);
const directory = {
  '$2N2252':{pins:['LED3.2','R1.1'],net_class:'auto_net',shunt_refs:['R1']},
  GND:{pins:['R1.2','U1.7'],net_class:'ground',shunt_refs:[]}
};
const ground = topologyPinTraces({nodes:[n],edges:[],net_directory:directory});
const ret = topologyPortColumns({n},new Set(),ground)[1];
assert.equal(ret.name,'$2N2252');
assert.equal(ret.tooltip,'LED3.2 · $2N2252\\n↳ R1.1 — R1.2 · GND');
const chip = {...box.n,kind:'mcu_soc',power_ports:[],
  output_ports:[{pin_number:'3',pin_name:'PA4',net:'CTRL'}]};
for (const net of ['CTRL','$2N2252']) {
  const lamp = {...n,category_zh:'指示灯',power_ports:[n.power_ports[0]],
    input_ports:[{pin_number:'2',pin_name:'K',net}]};
  const control = {...edge,target_ref:'LED3',label:'GPIO',
    pin_pairs:[{source_pin:'3',source_net:'CTRL',target_pin:'2',target_net:net}],
    series_components:net==='CTRL'?[]:[{refdes:'R1',nets:[net,'CTRL']}]};
  const traces = topologyPinTraces({nodes:[lamp,chip],edges:[control]});
  const b = {n:lamp,incoming:[{edges:[control]}],outgoing:[]};
  const col = topologyPortColumns(b,new Set(['tx']),traces)[1];
  assert.equal(col.name,net==='CTRL'?'U1.3':net);
  assert.ok(col.tooltip.includes('U1.3 · PA4 · CTRL'));
  assert.equal(col.tooltip.includes('R1'),net!=='CTRL');
  assert.ok(traces.lines.get('tx')[0].includes('LED3.2 · K'));
}
"""
    subprocess.run(
        [node, "-"], input=source.read_text(encoding="utf-8") + checks, encoding="utf-8", check=True
    )


class _TopologyUiContractParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.tool_views: set[str] = set()
        self._in_script = False
        self.scripts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        if elem_id := attr_map.get("id"):
            self.ids.add(elem_id)
        if tool_view := attr_map.get("data-tool-view"):
            self.tool_views.add(tool_view)
        if tag == "script":
            self._in_script = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self._in_script = False

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self.scripts.append(data)


@pytest.mark.node
@pytest.mark.ui_contract
def test_iframe_graph_assembly():
    index_html = ROOT / "jlc-extension/iframe/index.html"
    if index_html.is_file():
        html = index_html.read_text(encoding="utf-8")
    else:
        html = runpy.run_path(str(ROOT / "jlc-extension/build_iframe.py"))["assemble"]()

    parser = _TopologyUiContractParser()
    parser.feed(html)

    assert "topology" in parser.tool_views
    assert {"topologyWorkbenchPanel", "topoGraphCanvas", "topoExportMenu"} <= parser.ids
    assert "btnRailTopology" not in parser.ids

    script = "".join(parser.scripts)
    assert "TopologyWorkbench" in script
    assert "EpWatermark.stampCanvasTile(ctx)" in script
    assert "EpWatermark.stampCanvasTile(mini)" in script
    if node := shutil.which("node"):
        subprocess.run([node, "--check"], input=script, encoding="utf-8", check=True)
