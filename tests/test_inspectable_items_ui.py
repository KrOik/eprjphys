"""Regression & contract tests for the unified InspectableItem attribute-class system."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from test_iframe_dialog_surfaces import _find_playwright_module

ROOT = Path(__file__).resolve().parents[1]
SRC_JS = ROOT / "jlc-extension" / "iframe" / "src" / "js"


def _run_node(script: str) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    proc = subprocess.run(
        [node, "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=ROOT,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 0, f"Node failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return json.loads(proc.stdout.strip())


def _run_playwright(script: str) -> None:
    node = shutil.which("node")
    if not node or not (module := _find_playwright_module(node)):
        pytest.skip("Playwright or Node unavailable")
    proc = subprocess.run(
        [node, "-"],
        input=script,
        encoding="utf-8",
        cwd=ROOT,
        capture_output=True,
        timeout=75,
        env=dict(os.environ, PW_MODULE=module),
    )
    if "Executable doesn't exist" in proc.stderr:
        pytest.skip("Chromium unavailable")
    assert proc.returncode == 0, (
        f"Playwright failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )


def test_inspectable_items_geometry_and_registry_contract() -> None:
    """Attribute-class resolver handles all payload forms incl. routes[].chamfers."""
    mod_path = json.dumps(str(SRC_JS / "inspectable_items.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');
const sandbox = {{
  console,
  MIL_PER_MM: 39.37007874,
  ZOOM_HALF_MIL: 120,
  canLocateBoardInEda: () => true,
  escapeHtml: (s) => String(s ?? ''),
  translatePatchKind: (k) => k,
  translateSplitKind: (k) => k,
  splitTargetId: (s) => String(s.id || 'sp_auto'),
  normalizeSeverity: (l) => String(l || 'warn'),
  state: {{
    analysis: {{ summary: {{ net: '+3V3' }} }},
    pcbScene: {{ components: [{{ ref: 'U5', x: 42.5, y: 18.25 }}] }},
  }},
}};
vm.createContext(sandbox);
vm.runInContext(
  fs.readFileSync({mod_path}, 'utf8') +
  '\\nthis.__exports = {{ InspectableItems, InspectableItem, InspectableController }};',
  sandbox
);

const {{ InspectableItems, InspectableItem }} = sandbox.__exports;

// 1. Mode A pure-fill teardrop bridge patch: only routes_mm[].chamfers polygon coords
const teardropPatch = InspectableItems.from('patch', {{
  patch_id: 'td_bridge_1',
  kind: 'shove_trace',
  net: '+3V3',
  layer: 'Top Layer',
  routes_mm: [{{
    chamfers: [
      [[10, 20], [14, 20], [13, 26], [11, 26]],
    ],
  }}],
}}, {{ index: 0 }});

// 2. Envelope branch with Unicode arrow layer
const sceBranch = InspectableItems.from('envelope_branch', {{
  ref: 'LED1',
  bottleneck: {{ layer: 'Top Layer→VCC', x_mm: 6.83, y_mm: 1.3 }},
}}, {{ index: 0, net: '+3V3' }});

// 3. Hotspot targetId includes layer suffix consistently
const hotspot = InspectableItems.from('hotspot', {{
  rank: 2,
  layer: 'BottomLayer',
  x_mil: 393.7007874,
  y_mil: 787.4015748,
}}, {{ index: 1 }});

// 4. Component centroid fallback via pcbScene.components
const refOnly = InspectableItems.from('joint_step', {{
  patch_id: 'mlcc_1',
  kind: 'fit_mlcc',
  params: {{ refdes: 'U5' }},
}}, {{ index: 0, step: 1 }});

// 5. Custom registered attribute class inherits full behavior declaratively
InspectableItems.register('custom_thermal_zone', {{
  kind: 'custom_thermal_zone',
  tab: 'hotspots',
  id: (r) => 'ctz_' + r.zone_id,
  label: (r) => '热区 ' + r.zone_id,
  focusSpanMm: 10,
}});
const custom = InspectableItems.from('custom_thermal_zone', {{
  zone_id: 'Z9',
  net: 'VIN',
  layer: 'TopLayer',
  bbox_mm: [2, 4, 8, 12],
}});

console.log(JSON.stringify({{
  teardrop: {{
    isInstance: teardropPatch instanceof InspectableItem,
    id: teardropPatch.id,
    xMm: teardropPatch.xMm,
    yMm: teardropPatch.yMm,
    bboxMm: teardropPatch.bboxMm,
    canFocus: teardropPatch.canFocusInternal(),
    canEda: teardropPatch.canLocateInEda(),
  }},
  sce: {{
    id: sceBranch.id,
    layer: sceBranch.layer,
    selectInStore: sceBranch.selectInStore,
    xMm: sceBranch.xMm,
    yMm: sceBranch.yMm,
  }},
  hotspot: {{
    id: hotspot.id,
    xMm: Math.round(hotspot.xMm),
    yMm: Math.round(hotspot.yMm),
  }},
  refOnly: {{
    id: refOnly.id,
    xMm: refOnly.xMm,
    yMm: refOnly.yMm,
    refdes: refOnly.refdes,
  }},
  custom: {{
    id: custom.id,
    label: custom.label,
    xMm: custom.xMm,
    yMm: custom.yMm,
    bboxMm: custom.bboxMm,
  }},
}}));
"""
    res = _run_node(script)
    assert res["teardrop"]["isInstance"] is True
    assert res["teardrop"]["id"] == "patch_td_bridge_1"
    assert res["teardrop"]["xMm"] == pytest.approx(12.0)
    assert res["teardrop"]["yMm"] == pytest.approx(23.0)
    assert res["teardrop"]["bboxMm"] == [10, 20, 14, 26]
    assert res["teardrop"]["canFocus"] is True
    assert res["teardrop"]["canEda"] is True

    assert res["sce"]["layer"] == "Top Layer->VCC"
    assert res["sce"]["selectInStore"] is False
    assert res["sce"]["xMm"] == pytest.approx(6.83)
    assert res["sce"]["yMm"] == pytest.approx(1.3)

    assert res["hotspot"]["id"] == "hs_2_BottomLayer"
    assert res["hotspot"]["xMm"] == 10
    assert res["hotspot"]["yMm"] == 20

    assert res["refOnly"]["id"] == "joint_mlcc_1"
    assert res["refOnly"]["xMm"] == pytest.approx(42.5)
    assert res["refOnly"]["yMm"] == pytest.approx(18.25)
    assert res["refOnly"]["refdes"] == "U5"

    assert res["custom"]["id"] == "ctz_Z9"
    assert res["custom"]["label"] == "热区 Z9"
    assert res["custom"]["xMm"] == pytest.approx(5.0)
    assert res["custom"]["yMm"] == pytest.approx(8.0)


def test_patches_and_all_tabs_internal_preview_and_explicit_eda_jump() -> None:
    """Click/dblclick preview internally without folding; explicit EDA jump updates first."""
    _run_playwright(
        BROWSER_PROBE.replace(
            "window.traceLog = [];", "traceWideningEnabled = () => true; window.traceLog = [];"
        )
    )


def test_release_hides_legacy_widening_in_both_editions() -> None:
    probe = BROWSER_PROBE.split("// 1. Single-click")[0].replace(
        "state.activeLayer = 'Top';",
        "filterAnalysisPatches(state.analysis); state.activeLayer = 'Top';",
    )
    _run_playwright(
        probe
        + r"""
      assert.deepEqual(
        await page.evaluate(() => __test.state.analysis.patches.map(p => p.patch_id)),
        ['p_via_bot'],
      );
      assert.equal(await page.evaluate(() => __test.state.analysis.downgraded.length), 0);
      assert.equal(
        await page.locator('.apply-widen, #jointBudgetW, [data-target-id="patch_p_td"]').count(),
        0,
      );
      assert.equal(await page.locator('[data-target-id="patch_p_via_bot"]').count() > 0, true);
      await page.close();
    }
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
"""
    )


BROWSER_PROBE = r"""
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PW_MODULE);
const html = require('./tests/physics_browser_fixture.cjs')();

(async () => {
  const browser = await chromium.launch({
    channel: process.env.EPRJPHYS_PLAYWRIGHT_CHANNEL || 'chrome',
  });
  try {
    for (const edition of ['advanced', 'standard']) {
      const page = await browser.newPage({ viewport: { width: 1480, height: 900 } });
      page.setDefaultTimeout(4500);
      const errors = [];
      page.on('pageerror', (e) => errors.push(String(e)));

      await page.setContent(html.replace('EngineController.init();', `
        const { renderRailOptions, filterAnalysisPatches } = window.__analysisFixture;
        const { selectFinding, buildPcbHighlightsFromState } = window.__renderingFixture;
        window.traceLog = [];
        window.eda = {
          dmt_Project: {
            getCurrentProjectInfo: async () => ({ uuid: 'proj-1', name: 'Demo' }),
          },
          dmt_SelectControl: {
            getCurrentDocumentInfo: async () => ({
              uuid: 'doc-1', documentType: 3, name: 'Board1',
            }),
          },
          pcb_Net: {
            unhighlightAllNets: async () => true,
            unselectAllNets: async () => true,
          },
          pcb_SelectControl: {
            clearSelected: async () => true,
            doCrossProbeSelect: async (...args) => {
              window.traceLog.push({ op: 'eda_crossprobe', args });
              return true;
            },
          },
          dmt_EditorControl: {
            zoomTo: async (x, y, z) => {
              window.traceLog.push({ op: 'eda_zoomTo', x, y, z });
              return true;
            },
            zoomToRegion: async (...args) => {
              window.traceLog.push({ op: 'eda_zoomToRegion', args });
              return true;
            },
          },
          sys_IFrame: {
            hideIFrame: async (id) => {
              const e = getPcbCanvasEngine();
              const t = e.activeTarget;
              const [sx, sy] = t ? e.worldToScreen(t.xMm, t.yMm) : [NaN, NaN];
              window.traceLog.push({
                op: 'eda_fold',
                id,
                activeTargetId: t ? t.id : null,
                activeLayer: e.activeLayer,
                centeredDeltaX: Math.round(sx - e.viewport.width / 2),
                centeredDeltaY: Math.round(sy - e.viewport.height / 2),
              });
              return true;
            },
          },
          sys_Message: { showToastMessage: () => {} },
        };

        PhysicsPanel.setMode('${edition}');
        state.boardToken = 'tok-1';
        state.loadedBoardIdentity = {
          documentUuid: 'doc-1', projectUuid: 'proj-1', boardName: 'Board1',
        };
        state.loadedDocumentUuid = 'doc-1';
        state.sample = null;
        state.pcbSceneToken = boardSceneKey('tok-1');
        state.pcbScene = {
          bbox_mm: [0, 0, 100, 80],
          layers: [{ name: 'Top' }, { name: 'Bottom' }],
          components: [{ ref: 'U2', x: 64, y: 22 }],
          traces: [
            { net: '+3V3', layer: 'Top', x1: 20, y1: 30, x2: 40, y2: 30, w: 0.25 },
            { net: '+3V3', layer: 'Bottom', x1: 55, y1: 45, x2: 75, y2: 45, w: 0.25 },
          ],
        };
        state.rails = [{ net: '+3V3', source_refs: ['U1'], sink_refs: ['U2'] }];
        renderRailOptions($('railSelect'), '+3V3');
        $('railSelect').disabled = false;

        state.analysis = {
          summary: {
            net: '+3V3', max_drop_mv: 62.4, peak_j_a_per_mm2: 145, primary_layer: 'Top',
          },
          layers: ['Top', 'Bottom'],
          heatmaps: [],
          findings: [
            {
              id: 'f_top', category: 'ir_drop', rule_code: 'PHY_CURRENT_DENSITY',
              severity_level: 'error', net: '+3V3', layer: 'Top', x_mm: 24, y_mm: 32,
              headline: '电流集中', fix_patch_ids: ['p_td'],
            },
          ],
          hotspots: [
            {
              rank: 1, severity_level: 'error', net: '+3V3', layer: 'Bottom',
              x_mm: 68, y_mm: 52, drop_mv: 58, current_density_a_mm2: 145,
            },
          ],
          overloaded_vias: [
            {
              via_id: 'V7', severity_level: 'error', net: '+3V3',
              x_mm: 33, y_mm: 41, current_a: 1.8, max_current_a: 1.2, utilization: 1.5,
            },
          ],
          return_path_violations: [
            {
              id: 'sp_1', net: 'USB_DP', kind: 'split_crossing', severity_level: 'warn',
              layer: 'Bottom', ref_layer: 'GND', x_mm: 48, y_mm: 26, length_mm: 2.1,
            },
          ],
          impedance: {
            single_ended_checks: [
              {
                net: 'CLK_50', layer: 'Bottom', z0_ohm: 64, target_z0_ohm: 50,
                deviation_pct: 28, passed: false, worst_point_mm: [72, 19],
                length_mm: 15, delay_ps: 98,
              },
            ],
            diff_pair_checks: [],
          },
          patches: [
            {
              patch_id: 'p_td',
              kind: 'shove_trace',
              net: '+3V3',
              layer: 'Top',
              headline: '建议边界泪滴铺铜',
              native_supported: true,
              routes_mm: [{
                chamfers: [[[28, 34], [32, 34], [31, 40], [29, 40]]],
              }],
              explanation: '焊盘边界泪滴铺铜加宽',
            },
            {
              patch_id: 'p_via_bot',
              kind: 'add_current_via',
              net: '+3V3',
              layer: 'Bottom',
              x_mm: 76,
              y_mm: 58,
              hole_mil: 12,
              diameter_mil: 24,
              native_supported: true,
              explanation: '底层热点并联载流过孔',
            },
          ],
          downgraded: [
            {
              net: '+3V3', layer: 'Bottom', kind: 'widen_trace',
              title: '局部铜颈优化', fix_suggestion: '适当拓宽底层走线',
              x_mm: 52, y_mm: 61,
            },
          ],
        };

        window.__test = {
          state,
          AppStore,
          PhysicsPanel,
          selectFinding,
          switchRightTab,
          buildPcbHighlightsFromState,
        };
        window.canvasState = () => {
          const e = getPcbCanvasEngine();
          const t = e.activeTarget;
          if (!t) return null;
          const [sx, sy] = e.worldToScreen(t.xMm, t.yMm);
          return {
            id: t.id,
            kind: t.kind,
            layer: e.activeLayer,
            dx: Math.round(sx - e.viewport.width / 2),
            dy: Math.round(sy - e.viewport.height / 2),
            xMm: t.xMm,
            yMm: t.yMm,
          };
        };

        state.activeLayer = 'Top';
        renderKpis();
        renderLayerTabs();
        switchRightTab('patches');
        renderHeatmap();
      `));

      assert.deepEqual(errors, []);

      const waitCentered = (id, layer) => page.waitForFunction(
        ([wantId, wantLayer]) => {
          const s = canvasState();
          return Boolean(
            s && s.id === wantId && (!wantLayer || s.layer === wantLayer) &&
            Math.abs(s.dx) <= 1 && Math.abs(s.dy) <= 1
          );
        },
        [id, layer || '']
      );

      // 1. Single-click on Mode A teardrop patch (coords only in routes_mm[].chamfers)
      const tdRow = page.locator('.phy-table-patches tr[data-target-id="patch_p_td"]');
      await tdRow.locator('td:nth-child(3)').click();
      await waitCentered('patch_p_td', 'Top');
      const tdPos = await page.evaluate(() => canvasState());
      assert.equal(tdPos.xMm, 30);
      assert.equal(tdPos.yMm, 37);
      const actPatch = await page.locator('.phy-table-patches tr.row-active')
        .getAttribute('data-target-id');
      assert.equal(actPatch, 'patch_p_td');
      assert.equal(await page.evaluate(() => traceLog.length), 0);
      // Patch carrying `headline` must NOT be coerced into `finding` in Inspector
      assert.equal(await page.locator('#btnInsPhyLocate').count(), 1);
      assert.equal(await page.locator('#btnInsPhyLocateEda').count(), 1);
      assert.equal(await page.locator('#btnInsPhyGoPatches').count(), 1);
      assert.match(await page.locator('#edsInspectorBody').innerText(), /30\.00, 37\.00/);

      // Even if showPatchOverlay is disabled, the focused patch stays highlighted
      const focusedStillHighlighted = await page.evaluate(() => {
        window.__test.state.showPatchOverlay = false;
        const hi = window.__test.buildPcbHighlightsFromState(null);
        window.__test.state.showPatchOverlay = true;
        return hi.modifiedPoints.some((m) => m.hoverKey === 'p_td' && m.focused === true);
      });
      assert.equal(focusedStillHighlighted, true);

      // 2. Single-click on Bottom-layer patch switches copper layer & centers canvas
      const botRow = page.locator('.phy-table-patches tr[data-target-id="patch_p_via_bot"]');
      await botRow.locator('td:nth-child(3)').click();
      await waitCentered('patch_p_via_bot', 'Bottom');
      assert.equal(await page.evaluate(() => traceLog.length), 0);

      // 3. Double-click on 改版建议 row STILL stays strictly internal (never jumps to EDA)
      await tdRow.locator('td:nth-child(3)').dblclick();
      await waitCentered('patch_p_td', 'Top');
      assert.equal(await page.evaluate(() => traceLog.length), 0);

      // 3b. Keyboard Enter on a table row previews internally (tabindex="0")
      await botRow.focus();
      await botRow.press('Enter');
      await waitCentered('patch_p_via_bot', 'Bottom');
      assert.equal(await page.evaluate(() => traceLog.length), 0);

      // 4. Clicking row 定位 button (.loc-patch) stays internal without jumping to EDA
      await botRow.locator('.loc-patch').click();
      await waitCentered('patch_p_via_bot', 'Bottom');
      assert.equal(await page.evaluate(() => traceLog.length), 0);

      // 5. Clicking locatable 优化建议 (downgradedHtml) focuses internal canvas
      await page.locator('.advice-item[data-target-id="advice_0"] .advice-target').click();
      await waitCentered('advice_0', 'Bottom');
      assert.equal(await page.evaluate(() => traceLog.length), 0);

      // 6. Clicking explicit 跳转 EDA button updates internal canvas BEFORE folding
      await tdRow.locator('[data-entity-action="eda"]').click();
      await page.waitForFunction(() => traceLog.some((e) => e.op === 'eda_fold'));
      const foldEvt = await page.evaluate(() => traceLog.find((e) => e.op === 'eda_fold'));
      assert.ok(foldEvt, 'Explicit 跳转 EDA must fold panel');
      assert.equal(foldEvt.activeTargetId, 'patch_p_td');
      assert.equal(foldEvt.activeLayer, 'Top');
      assert.ok(
        Math.abs(foldEvt.centeredDeltaX) <= 1 && Math.abs(foldEvt.centeredDeltaY) <= 1,
        'Internal canvas must be centered BEFORE hideIFrame folds panel'
      );

      // Reset trace & restore panel expanded state for checking all other tabs uniformly
      await page.evaluate(() => {
        traceLog.length = 0;
        if (window.EprjPhysShell && window.EprjPhysShell.markPanelExpanded) {
          window.EprjPhysShell.markPanelExpanded();
        }
      });

      // 7. Hotspots tab: single-click & dblclick stay internal, layer switches
      await page.evaluate(() => window.__test.switchRightTab('hotspots'));
      const hsRow = page.locator('.phy-table-hotspots tr[data-target-id="hs_1_Bottom"]');
      await hsRow.locator('td:nth-child(4)').click();
      await waitCentered('hs_1_Bottom', 'Bottom');
      const actHs = await page.locator('.phy-table-hotspots tr.row-active')
        .getAttribute('data-target-id');
      assert.equal(actHs, 'hs_1_Bottom');
      await hsRow.locator('td:nth-child(4)').dblclick();
      assert.equal(await page.evaluate(() => traceLog.length), 0);

      // 8. Vias tab: single-click & dblclick stay internal
      await page.evaluate(() => window.__test.switchRightTab('vias'));
      const viaRow = page.locator('.phy-table-vias tr[data-target-id="via_V7"]');
      await viaRow.locator('td:nth-child(2)').click();
      await waitCentered('via_V7', '');
      await viaRow.locator('td:nth-child(2)').dblclick();
      assert.equal(await page.evaluate(() => traceLog.length), 0);

      // 9. Splits tab: single-click, .loc-row, and dblclick stay internal
      await page.evaluate(() => window.__test.switchRightTab('splits'));
      const spRow = page.locator('.phy-table-splits tr[data-target-id="sp_1"]');
      await spRow.locator('td:nth-child(2)').click();
      await waitCentered('sp_1', 'Bottom');
      await spRow.locator('.loc-row').click();
      await spRow.locator('td:nth-child(2)').dblclick();
      assert.equal(await page.evaluate(() => traceLog.length), 0);

      // 10. Impedance tab: single-click stays internal & updates Inspector
      await page.evaluate(() => window.__test.switchRightTab('impedance'));
      await page.locator('tr[data-kind="se"] td:nth-child(2)').click();
      await waitCentered('imp_se_0_CLK_50', 'Bottom');
      assert.equal(await page.evaluate(() => traceLog.length), 0);
      const impSelId = await page.evaluate(
        () => window.__test.AppStore.selection && window.__test.AppStore.selection.id
      );
      assert.equal(impSelId, 'imp_se_0_CLK_50');

      // 11. Offline/demo mode: .loc-patch stays ENABLED and 跳转 EDA is hidden on rows
      await page.evaluate(() => {
        window.__test.state.sample = { name: 'demo' };
        window.__test.switchRightTab('patches');
      });
      const locDisabled = await tdRow.locator('.loc-patch').isDisabled();
      assert.equal(locDisabled, false);
      const edaBtnCount = await page.locator('.phy-table-patches [data-entity-action="eda"]')
        .count();
      assert.equal(edaBtnCount, 0);

      // 12. Standard-mode offline Inspector keeps internal 定位 + #stdStitchList row-active
      if (edition === 'standard') {
        await page.evaluate(() => {
          const f = window.__test.state.analysis.findings[0];
          window.__test.selectFinding(f, f.id, 'finding');
        });
        assert.equal(
          await page.locator('#edsInspectorBody [data-finding-locate]').isDisabled(),
          false
        );
        assert.equal(
          await page.locator('#edsInspectorBody [data-std-preview]').isVisible(),
          true
        );

        await page.evaluate(() => {
          window.__test.state.stitchPlan = {
            board_token: 'tok-1',
            patches: [
              { patch_id: 'sv1', net: 'GND', kind: 'add_stitching_via', x_mm: 18, y_mm: 44 },
              { patch_id: 'sv2', net: 'GND', kind: 'add_stitching_via', x_mm: 62, y_mm: 24 },
            ],
            blocked: [],
          };
          window.__test.PhysicsPanel.drawer('stitchDrawer', true);
        });
        const stitchRow = page.locator('#stdStitchList tr[data-target-id="stitch_via_sv2"]');
        await stitchRow.locator('td:nth-child(2)').click();
        await waitCentered('stitch_via_sv2', '');
        const actStitch = await page.locator('#stdStitchList tr.row-active')
          .getAttribute('data-target-id');
        assert.equal(actStitch, 'stitch_via_sv2');
        assert.equal(await page.evaluate(() => traceLog.length), 0);
      }

      assert.deepEqual(errors, []);
      await page.close();
    }
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
"""
