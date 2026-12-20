"""Integration tests for upgraded task_module.js and KiCad/parse_warnings pipeline wiring."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from eprjphys.pipeline import run_analyze, run_validate

REPO_ROOT = Path(__file__).resolve().parents[1]
TASK_MODULE_JS = REPO_ROOT / "jlc-extension" / "task_module.js"

_NODE_HARNESS = r"""
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const code = fs.readFileSync(process.argv[2], 'utf8');

function makeLine(id, net, layer, sx, sy, ex, ey, w) {
  return {
    getState_PrimitiveId: () => id,
    getState_Net: () => net,
    getState_Layer: () => layer,
    getState_StartX: () => sx,
    getState_StartY: () => sy,
    getState_EndX: () => ex,
    getState_EndY: () => ey,
    getState_LineWidth: () => w,
  };
}

function makeEda(opts) {
  const log = [];
  const drcSeq = opts.drcSeq.slice();
  const eda = {
    pcb_Drc: { checkDetailed: async () => { log.push('drc'); return drcSeq.shift(); } },
    pcb_Document: {
      beginCommandGroup: async () => { log.push('begin'); return { groupId: 'g1' }; },
      commitCommandGroup: async (g) => { log.push('commit:' + g); },
      rollbackCommandGroup: async (g) => { log.push('rollback:' + g); },
    },
    pcb_PrimitiveVia: {
      create: async (...args) => { log.push('via:' + JSON.stringify(args)); },
    },
    pcb_PrimitivePour: { rebuildAllCopperRegions: async () => { log.push('pour'); } },
  };
  if (opts.lineApi !== false) {
    eda.pcb_PrimitiveLine = {
      getAll: async (net, layer) => {
        log.push('getAll:' + net + ':' + layer);
        return opts.lines || [];
      },
      modify: async (id, props) => { log.push('modify:' + id + ':' + props.lineWidth); },
    };
  }
  return { eda, log };
}

function loadModule(eda) {
  const ctx = vm.createContext({
    eda, Date, JSON, Math, Number, String, Map, Object, Array, Error, TypeError, Promise,
  });
  vm.runInContext(code + '\n;globalThis.__m = eprjphysTaskModule;', ctx);
  return ctx.__m;
}

async function apply(mod, patches) {
  const res = await mod.handlers['/bridge/eprjphys/apply-patches']({ patches });
  return JSON.parse(res.eprjphysPatchJson);
}

const VIA = {
  kind: 'add_current_via', net: 'VCC_3V3', x_mil: 700, y_mil: 400, hole_mil: 12, diameter_mil: 24,
};

const BASE_ERR = [
  { rule: 'Clearance', message: 'Track to Pad', layer: 1, x: 100.2, y: 200.4, primitiveId: 'a' },
  { rule: 'Clearance', message: 'Track to Pad', layer: 1, x: 100.2, y: 200.4, primitiveId: 'b' },
  { rule: 'Width', message: 'Track too narrow', layer: 1, x: 10, y: 10 },
];

(async () => {
  const out = {};

  // 1) widen_trace success + legacy via patch -> committed.
  {
    const lines = [
      makeLine('L_other', 'VCC_3V3', 1, 0, 0, 50, 0, 10),
      makeLine('L_target', 'VCC_3V3', 1, 600, 400, 200, 400, 20),
    ];
    const { eda, log } = makeEda({ lines, drcSeq: [{ errors: BASE_ERR }, { errors: BASE_ERR }] });
    const mod = loadModule(eda);
    const r = await apply(mod, [
      { patch_id: 'p_widen_01', kind: 'widen_trace', net: 'VCC_3V3', layer: 'TopLayer',
        start_mil: [200, 400], end_mil: [600, 400], target_width_mil: 30 },
      { patch_id: 'legacy', net: 'VCC_3V3', x_mil: 700, y_mil: 400, hole_mil: 12,
        diameter_mil: 24 },
    ]);
    assert.equal(r.ok, true, JSON.stringify(r));
    assert.equal(r.committed, true);
    assert.equal(r.appliedCount, 2);
    assert.equal(r.results[0].status, 'applied');
    assert.equal(r.results[0].primitiveId, 'L_target');
    assert.ok(log.includes('modify:L_target:30'));
    assert.ok(log.includes('commit:g1'));
    out.widenCommitted = true;
  }

  // 2) DRC multiset: fix one error while introducing a different one -> rollback.
  {
    const after = [
      BASE_ERR[0],
      BASE_ERR[2],
      { rule: 'Clearance', message: 'Via to Track', layer: 1, x: 701, y: 400 },
    ];
    const { eda, log } = makeEda({ drcSeq: [{ errors: BASE_ERR }, { errors: after }] });
    const mod = loadModule(eda);
    const r = await apply(mod, [VIA]);
    assert.equal(r.beforeErrors, 3);
    assert.equal(r.afterErrors, 3);
    assert.equal(r.ok, false, JSON.stringify(r));
    assert.equal(r.rolledBack, true);
    assert.equal(r.newErrors, 1);
    assert.equal(r.drcDiffMode, 'fingerprint');
    assert.ok(log.includes('rollback:g1'));
    out.multisetRollback = true;
  }

  // 3) Volatile primitive ids & sub-mil jitter do not trigger false rollback.
  {
    const jitter = BASE_ERR.map(
      (e, i) => Object.assign({}, e, { primitiveId: 'new' + i, x: e.x + 0.1 }),
    );
    const drcSeq = [{ errors: BASE_ERR }, { result: { errors: jitter } }];
    const { eda, log } = makeEda({ drcSeq });
    const mod = loadModule(eda);
    const r = await apply(mod, [VIA]);
    assert.equal(r.ok, true, JSON.stringify(r));
    assert.equal(r.newErrors, 0);
    assert.ok(log.includes('commit:g1'));
    out.stableFingerprint = true;
  }

  // 4) Count-only reports may diagnose increases but cannot prove existing errors unchanged.
  {
    const { eda } = makeEda({ drcSeq: [{ errorCount: 0 }, { errorCount: 3 }] });
    const mod = loadModule(eda);
    const r = await apply(mod, [VIA]);
    assert.equal(r.ok, false);
    assert.equal(r.rolledBack, true);
    assert.equal(r.drcDiffMode, 'count');
    assert.equal(r.drcIncomplete, true);
    const baseline = makeEda({ drcSeq: [{ errorCount: 2 }, { errorCount: 3 }] });
    const denied = await apply(loadModule(baseline.eda), [VIA]);
    assert.equal(denied.error, 'BASELINE_DRC_INCOMPLETE');
    assert.deepEqual(baseline.log, ['drc']);
    out.countFallback = true;
  }

  // 5) Unrecognized DRC schema fields never collapse to empty key -> rollback on swap.
  {
    const beforeCustom = [{ customTag: 'ERR_A', region: 'left', primitiveId: 'p1' }];
    const afterCustom = [{ customTag: 'ERR_B', region: 'right', primitiveId: 'p2' }];
    const { eda, log } = makeEda({
      drcSeq: [{ errors: beforeCustom }, { errors: afterCustom }],
    });
    const mod = loadModule(eda);
    const r = await apply(mod, [VIA]);
    assert.equal(r.ok, false, JSON.stringify(r));
    assert.equal(r.rolledBack, true);
    assert.equal(r.newErrors, 1);
    assert.ok(log.includes('rollback:g1'));
    out.unknownSchemaRollback = true;
  }

  // The same count cannot hide a new short, even under a nested result.
  for (const after of [
    { errorCount: 1 },
    { totalCount: 1, result: { violations: [{ rule: 'short', net: 'b' }] } },
  ]) {
    const before = { totalCount: 1, result: { violations: [{ rule: 'width', net: 'a' }] } };
    const { eda, log } = makeEda({ drcSeq: [before, after] });
    const mod = loadModule(eda);
    const r = await apply(mod, [VIA]);
    assert.equal(r.committed, false);
    assert.equal(r.rolledBack, true);
    if (after.result) {
      assert.equal(r.newErrors, 1);
      assert.equal(r.drcDiffMode, 'fingerprint');
    } else {
      assert.equal(r.drcIncomplete, true);
    }
    assert.equal(log.includes('commit:g1'), false);
    assert.equal(mod.extractDrcInfo({ totalCount: 1, result: { errors: [] } }).incomplete, true);
  }

  // Simulate an edit before dispatch, a tab change during baseline/final DRC,
  // and one between two primitive writes. The second PCB must never be edited.
  for (const when of ['dirty', 'baseline', 'primitive', 'final']) {
    const { eda, log } = makeEda({ drcSeq: [] });
    const mod = loadModule(eda);
    let current = 'A', checks = 0, writes = 0;
    mod.setExecutionGuard(async () => current === 'A' && when !== 'dirty');
    eda.pcb_Drc.checkDetailed = async () => {
      if (when === (++checks === 1 ? 'baseline' : 'final')) current = 'B';
      return [];
    };
    eda.pcb_PrimitiveVia.create = async () => {
      assert.equal(current, 'A');
      ++writes;
      if (when === 'primitive') current = 'B';
      return { primitiveId: 'via' };
    };
    const r = await apply(mod, [VIA, VIA]);
    assert.equal(r.error, 'BRIDGE_OWNERSHIP_LOST');
    assert.equal(r.committed, false);
    assert.equal(writes, {dirty:0, baseline:0, primitive:1, final:2}[when]);
    assert.equal(log.includes('commit:g1'), false);
    assert.equal(log.includes('rollback:g1'), writes > 0);
    assert.equal(mod.isIdle(), true);
    mod.setExecutionGuard(null);
  }

  {
    const { eda } = makeEda({ drcSeq: [] });
    const mod = loadModule(eda);
    let current = 'A', created = 0;
    mod.setExecutionGuard(async () => current === 'A');
    eda.pcb_Drc.getAllDifferentialPairs = async () => { current = 'B'; return []; };
    eda.pcb_Drc.createDifferentialPair = async () => { ++created; };
    await assert.rejects(mod.syncDiffRules([{p: 'D+', n: 'D-'}], []), /BRIDGE_OWNERSHIP_LOST/);
    assert.equal(created, 0);
    assert.equal(mod.isIdle(), true);
    mod.setExecutionGuard(null);
  }

  {
    const { eda } = makeEda({ drcSeq: [[], BASE_ERR] });
    let attempts = 0;
    eda.pcb_Document.rollbackCommandGroup = async () => ++attempts > 1;
    const mod = loadModule(eda);
    const r = await apply(mod, [VIA]);
    assert.equal(attempts, 1);
    assert.equal(r.error, 'ROLLBACK_FAILED');
    assert.equal(r.rolledBack, false);
    assert.equal(r.committed, false);
    eda.pcb_Drc.createDifferentialPair = async () => false;
    const rules = await mod.syncDiffRules([{p: 'D+', n: 'D-'}], []);
    assert.equal(rules.ok, false);
    assert.equal(rules.diffPairsCreated.length, 0);
  }

  process.stdout.write(JSON.stringify(out) + '\n');
})().catch((err) => {
  process.stderr.write(String(err && err.stack ? err.stack : err) + '\n');
  process.exit(1);
});
"""

_MINI_KICAD_PCB = """(kicad_pcb (version 20240108) (generator pcbnew)
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (net 0 "")
  (net 1 "+5V")
  (net 2 "GND")
  (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts"))
  (footprint "R_0603" (layer "F.Cu") (at 5 10)
    (property "Reference" "J1")
    (pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu") (net 1 "+5V"))
  )
  (footprint "R_0603" (layer "F.Cu") (at 25 10)
    (property "Reference" "U1")
    (pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu") (net 1 "+5V"))
  )
  (segment (start 5 10) (end 25 10) (width 1.0) (layer "F.Cu") (net 1))
  (zone (net 2) (net_name "GND") (layer "B.Cu")
    (polygon (pts (xy 1 1) (xy 29 1) (xy 29 19) (xy 1 19)))
  )
)
"""


def test_task_module_widen_trace_and_drc_multiset_rollback(tmp_path: Path) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    harness = tmp_path / "task_module_harness.cjs"
    harness.write_text(_NODE_HARNESS, encoding="utf-8")
    proc = subprocess.run(
        [node, str(harness), str(TASK_MODULE_JS)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}"
    result = json.loads(proc.stdout.strip())
    assert result == {
        "widenCommitted": True,
        "multisetRollback": True,
        "stableFingerprint": True,
        "countFallback": True,
        "unknownSchemaRollback": True,
    }


def test_pipeline_validate_and_analyze_kicad_pcb_with_parse_warnings(tmp_path: Path) -> None:
    pcb_path = tmp_path / "mini_board.kicad_pcb"
    pcb_path.write_text(_MINI_KICAD_PCB, encoding="utf-8")

    val = run_validate(pcb_path)
    assert val["valid_parse"] is True
    assert val["copper_layers"] == 2
    assert val["traces"] == 1
    assert "parse_warnings" in val
    assert any("unfilled" in w.lower() or "zone" in w.lower() for w in val["parse_warnings"])

    res = run_analyze(
        pcb_path,
        net="+5V",
        source_refs=["J1"],
        sink_refs=["U1"],
        voltage_v=5.0,
        current_a=2.0,
        dx_mm=0.5,
        skip_return_path=True,
    )
    assert res["target_net"] == "+5V"
    assert res["max_ir_drop_mv"] > 0.0


_T8_NODE_HARNESS = r"""
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const code = fs.readFileSync(process.argv[2], 'utf8');
const MM_TO_MIL = 1 / 0.0254;

function makeLine(id, net, layer, sx, sy, ex, ey, w) {
  return {
    getState_PrimitiveId: () => id,
    getState_Net: () => net,
    getState_Layer: () => layer,
    getState_StartX: () => sx,
    getState_StartY: () => sy,
    getState_EndX: () => ex,
    getState_EndY: () => ey,
    getState_LineWidth: () => w,
  };
}

function makeEda(opts) {
  const log = [];
  const drcSeq = opts.drcSeq.slice();
  let createSeq = 0;
  const eda = {
    pcb_Drc: { checkDetailed: async () => { log.push('drc'); return drcSeq.shift(); } },
    pcb_Document: {
      beginCommandGroup: async () => { log.push('begin'); return { groupId: 'g_t8' }; },
      commitCommandGroup: async (g) => { log.push('commit:' + g); },
      rollbackCommandGroup: async (g) => { log.push('rollback:' + g); },
    },
    pcb_PrimitiveVia: {
      create: async (...args) => { log.push('via:' + JSON.stringify(args)); },
    },
    pcb_PrimitivePour: { rebuildAllCopperRegions: async () => { log.push('pour'); } },
  };
  if (opts.lineApi !== false) {
    eda.pcb_PrimitiveLine = {
      getAll: async (net, layer) => {
        log.push('getAll:' + net + ':' + layer);
        return opts.lines || [];
      },
      modify: async (id, props) => {
        log.push('modify:' + id + ':' + Math.round(props.lineWidth));
        return true;
      },
    };
    if (opts.createApi !== false) {
      eda.pcb_PrimitiveLine.create = async (net, layer, sx, sy, ex, ey, w) => {
        createSeq += 1;
        const cid = 'L_new_' + createSeq;
        log.push('create:' + cid + ':' + net + ':' + layer + ':' + Math.round(w));
        return { getState_PrimitiveId: () => cid };
      };
    }
  }
  return { eda, log };
}

function loadModule(eda) {
  const ctx = vm.createContext({
    eda, Date, JSON, Math, Number, String, Map, Set, Object, Array, Error, TypeError, Promise,
  });
  vm.runInContext(code + '\n;globalThis.__m = eprjphysTaskModule;', ctx);
  return ctx.__m;
}

async function apply(mod, patches) {
  const res = await mod.handlers['/bridge/eprjphys/apply-patches']({ patches });
  return JSON.parse(res.eprjphysPatchJson);
}

const SHOVE_PATCH = {
  patch_id: 'p_shove_01',
  kind: 'shove_trace',
  net: 'VCC_3V3',
  layer: 'TopLayer',
  target_width_mm: 0.6,
  routes_mm: [
    {
      original: [0, 0, 10, 0, 0.25],
      points: [[0, 0], [0.15, 0.15], [9.85, 0.15], [10, 0]],
      widths: [0.6, 0.6, 0.6],
    },
  ],
};

const STRAP_PATCH = {
  patch_id: 'p_strap_01',
  kind: 'add_copper_strap',
  net: 'VCC_3V3',
  layer: 'TopLayer',
  target_width_mm: 0.8,
  routes_mm: [
    {
      points: [[2, 5], [6, 5]],
      widths: [0.8],
      support: [[2, 5], [6, 5]],
    },
  ],
};

const BASE_ERR = [
  { rule: 'Clearance', message: 'Preexisting', layer: 1, x: 50, y: 50, primitiveId: 'e1' },
];

(async () => {
  const out = {};

  // 1) shove_trace apply + commit (2 shoulders created, main span modified).
  {
    const lines = [
      makeLine('L_shove', 'VCC_3V3', 1, 0, 0, 10 * MM_TO_MIL, 0, 0.25 * MM_TO_MIL),
    ];
    const { eda, log } = makeEda({ lines, drcSeq: [{ errors: BASE_ERR }, { errors: BASE_ERR }] });
    const mod = loadModule(eda);
    const r = await apply(mod, [SHOVE_PATCH]);
    assert.equal(r.ok, true, JSON.stringify(r));
    assert.equal(r.committed, true);
    assert.equal(r.appliedCount, 1);
    assert.equal(r.results[0].status, 'applied');
    assert.equal(r.results[0].kind, 'shove_trace');
    assert.equal(r.results[0].primitiveId, 'L_shove');
    assert.equal(r.results[0].createdIds.length, 2);
    assert.ok(log.includes('commit:g_t8'));
    out.shoveCommitted = true;
  }

  // 2) shove_trace rollback on new DRC error.
  {
    const lines = [
      makeLine('L_shove', 'VCC_3V3', 1, 0, 0, 10 * MM_TO_MIL, 0, 0.25 * MM_TO_MIL),
    ];
    const after = BASE_ERR.concat([
      { rule: 'Clearance', message: 'Shove Track to Pad', layer: 1, x: 120, y: 6 },
    ]);
    const { eda, log } = makeEda({ lines, drcSeq: [{ errors: BASE_ERR }, { errors: after }] });
    const mod = loadModule(eda);
    const r = await apply(mod, [SHOVE_PATCH]);
    assert.equal(r.ok, false, JSON.stringify(r));
    assert.equal(r.committed, false);
    assert.equal(r.rolledBack, true);
    assert.equal(r.newErrors, 1);
    assert.ok(log.includes('rollback:g_t8'));
    out.shoveRollback = true;
  }

  // 3) add_copper_strap apply + commit.
  {
    const { eda, log } = makeEda({
      lines: [], drcSeq: [{ errors: BASE_ERR }, { errors: BASE_ERR }],
    });
    const mod = loadModule(eda);
    const r = await apply(mod, [STRAP_PATCH]);
    assert.equal(r.ok, true, JSON.stringify(r));
    assert.equal(r.committed, true);
    assert.equal(r.appliedCount, 1);
    assert.equal(r.results[0].status, 'applied');
    assert.equal(r.results[0].kind, 'add_copper_strap');
    assert.equal(r.results[0].createdIds.length, 1);
    assert.ok(log.some((e) => e.startsWith('create:L_new_1:VCC_3V3:1:')));
    assert.ok(log.includes('commit:g_t8'));
    out.strapCommitted = true;
  }

  // 4) add_copper_strap rollback on new DRC error.
  {
    const after = BASE_ERR.concat([
      { rule: 'Clearance', message: 'Strap to Track', layer: 1, x: 160, y: 197 },
    ]);
    const { eda, log } = makeEda({ lines: [], drcSeq: [{ errors: BASE_ERR }, { errors: after }] });
    const mod = loadModule(eda);
    const r = await apply(mod, [STRAP_PATCH]);
    assert.equal(r.ok, false, JSON.stringify(r));
    assert.equal(r.committed, false);
    assert.equal(r.rolledBack, true);
    assert.equal(r.newErrors, 1);
    assert.ok(log.includes('rollback:g_t8'));
    out.strapRollback = true;
  }

  // 5) Graceful skip when pcb_PrimitiveLine.create is unavailable.
  {
    const { eda } = makeEda({
      createApi: false,
      lines: [],
      drcSeq: [{ errors: BASE_ERR }],
    });
    const mod = loadModule(eda);
    const r = await apply(mod, [SHOVE_PATCH, STRAP_PATCH]);
    assert.equal(r.ok, false);
    assert.equal(r.error, 'NO_PATCHES_APPLIED');
    assert.equal(r.results[0].status, 'skipped');
    assert.equal(r.results[0].reason, 'PRIMITIVE_LINE_API_UNAVAILABLE');
    assert.equal(r.results[1].status, 'skipped');
    assert.equal(r.results[1].reason, 'PRIMITIVE_LINE_API_UNAVAILABLE');
    out.gracefulSkip = true;
  }

  process.stdout.write(JSON.stringify(out) + '\n');
})().catch((err) => {
  process.stderr.write(String(err && err.stack ? err.stack : err) + '\n');
  process.exit(1);
});
"""


def test_task_module_shove_trace_and_copper_strap_apply_and_rollback(tmp_path: Path) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    harness = tmp_path / "task_module_t8_harness.cjs"
    harness.write_text(_T8_NODE_HARNESS, encoding="utf-8")
    proc = subprocess.run(
        [node, str(harness), str(TASK_MODULE_JS)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}"
    result = json.loads(proc.stdout.strip())
    assert result == {
        "shoveCommitted": True,
        "shoveRollback": True,
        "strapCommitted": True,
        "strapRollback": True,
        "gracefulSkip": True,
    }
