"""Shared Node.js canvas layout and system diagram invariant helpers."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from eprjphys.adapters.topology import load_project_topology

ROOT = Path(__file__).resolve().parents[2]


def assert_topology_canvas_layout_js(board_path: Path) -> None:
    """Run ``topology_layout.js`` invariants against *board_path* via Node."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for canvas layout checks")
    t = load_project_topology(board_path)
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


def assert_system_diagram_and_harnesses_js(board_path: Path, center: str) -> None:
    """Run ``topology_blocks.js`` + ``topology_filters.js`` invariants against *board_path*."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for canvas layout checks")
    data = load_project_topology(board_path).to_canonical_dict()
    js = ROOT / "jlc-extension/iframe/src/js"
    checks = r"""
const assert = require('node:assert/strict');
const {nodes,edges} = data, roles = topologyRoles(nodes,edges);
assert.equal(roles.get(center).side,'center');
const catalog = topologyCatalog(data);
assert.equal(catalog.rails.size, data.power_tree.length);
assert.equal(catalog.dataIds.size, edges.filter(e => e.domain==='data').length);
if (center==='U139') {
  assert.ok(catalog.voltages.get('0.85 V').length>=2);
  assert.equal(catalog.signals.get('CAN').length,4);
  assert.equal(catalog.signals.get('UART').length,2);
}
if (center==='U1') {
  assert.equal(roles.get('USB1').side,'left');
  assert.equal(roles.get('H2').side,'right');
  assert.equal(roles.get('LDO1').side,'bottom');
  assert.equal(roles.get('X1').side,'top');
  assert.equal(topologyRoles(nodes,edges,'U2').get('U2').side,'center');
}
for (const group of [true,false]) {
  const {boxes,wires,strokes,width,height} = topologyBlockLayout(nodes,edges,{group,roles});
  const hub = boxes.find(b => b.hub);
  assert.equal(hub.n.refdes,center);
  assert.equal(hub.members.length,1);
  assert.ok(strokes.some(s => s.harness && s.edges.length>2));
  assert.deepEqual(new Set(strokes.flatMap(s => s.edges)),new Set(wires.flatMap(w => w.edges)));
  for (const b of boxes) {
    if (b.side==='bottom') assert.ok(b.y>hub.y);
    if (b.side==='top') assert.ok(b.y<hub.y);
    for (const ports of Object.values(b.ports)) {
      for (const d of ['data','power','clock']) {
        const bank=ports.filter(p => p.wire.domain===d);
        if (bank.length>2) assert.equal(new Set(bank.map(p => p.point.join(','))).size,1);
      }
    }
  }
  for (const s of strokes) {
    const [[x,y],[u,v]]=s.points;
    assert.ok(s.edges.every(e => e.domain===s.domain));
    assert.ok(x===u || y===v);
    assert.ok(s.points.every(([x,y]) => x>=0 && y>=0 && x<=width && y<=height));
    for (const b of boxes) {
      assert.ok(Math.max(x,u)<=b.x || Math.min(x,u)>=b.x+b.w ||
                Math.max(y,v)<=b.y || Math.min(y,v)>=b.y+b.h);
    }
  }
}
"""
    subprocess.run(
        [node, "-"],
        input=(js / "topology_blocks.js").read_text(encoding="utf-8")
        + (js / "topology_filters.js").read_text(encoding="utf-8")
        + f"\nconst data = {json.dumps(data)}, center = {json.dumps(center)};\n"
        + checks,
        encoding="utf-8",
        check=True,
    )
