"""Browser tests for pinning a single DC Drop baseline and rendering inline KPI deltas."""

import pytest

from test_physics_result_views import _run_browser_probe

pytestmark = pytest.mark.browser


def test_dc_baseline_pin_deltas_incomparable_and_clear():
    _run_browser_probe(r"""
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PW_MODULE);
const html = require('node:fs').readFileSync('jlc-extension/iframe/index.html', 'utf8');

const harness = `
  window.__dcTest = {
    state,
    applyAnalysisResult,
    renderKpis,
    renderRightPane,
    PhysicsPanel,
    shouldClearDcBaselineForBoard,
    syncDcBaselineButton,
    setAnalysis(data, net, coupled) {
      applyAnalysisResult(data, 'computed', net, coupled, { silentBanner: true });
    },
  };
  state.boardToken = 'board_doc_1';
  state.geometryHash = 'geom_v1';
  state.filename = 'demo_power.epro2';
  state.loadedDocumentUuid = 'doc-uuid-1';
  state.loadedBoardIdentity = { documentUuid: 'doc-uuid-1', projectUuid: 'proj-uuid-1', projectName: 'Demo' };
  state.rails = [
    { net: '+3V3', nominal_voltage_v: 3.3, analyzable: true },
    { net: '+5V0', nominal_voltage_v: 5.0, analyzable: true },
  ];
  const sel = $('railSelect');
  sel.disabled = false;
  sel.innerHTML = '<option value="+3V3">+3V3 3.3 V</option><option value="+5V0">+5V0 5.0 V</option>';
  sel.value = '+3V3';
  const stk = $('readinessStackupPreset');
  stk.innerHTML =
    '<option value="">自动识别</option>' +
    '<option value="jlc_4l_1oz">1 oz 叠层</option>' +
    '<option value="jlc_4l_2oz">2 oz 叠层</option>';
  stk.value = 'jlc_4l_1oz';
  $('inputVoltage').value = '3.3';
  $('inputCurrent').value = '5.0';
  $('phyAdvAmbientTempC').value = '25';
  $('chkLoopGnd').checked = false;
  $('chkCoupled').checked = true;
  renderKpis();
  PhysicsPanel.sync();
`;

(async () => {
  const browser = await chromium.launch({
    channel: process.env.EPRJPHYS_PLAYWRIGHT_CHANNEL || 'chrome',
  });
  try {
    const page = await browser.newPage({ viewport: { width: 1360, height: 860 } });
    page.setDefaultTimeout(4000);
    await page.setContent(html.replace('EngineController.init();', harness));

    // Disabled before any solved analysis
    assert.equal(await page.locator('#btnDcBaseline').isDisabled(), true);
    assert.equal(await page.locator('#btnDcBaseline').getAttribute('aria-pressed'), 'false');
    assert.equal(await page.locator('#dcBaselineBar').isVisible(), false);

    // First solve (+3V3, 1 oz, 5 A, 25 C)
    await page.evaluate(() => {
      window.__dcTest.setAnalysis({
        summary: {
          net: '+3V3', voltage_v: 3.3, current_a: 5.0, ambient_temp_c: 25,
          max_drop_mv: 61.0, peak_j_a_per_mm2: 52.8, peak_temp_c: 58.6, peak_temp_rise_c: 33.6,
          overloaded_vias_count: 2, coupled: true,
        },
        layers: ['TopLayer', 'BottomLayer'],
        heatmaps: [{ layer: 'TopLayer', grid: [[1, 2], [3, 4]] }],
        patches: [],
      }, '+3V3', true);
    });
    assert.equal(await page.locator('#btnDcBaseline').isDisabled(), false);

    // Disabled while a solve is running
    await page.evaluate(() => {
      window.__dcTest.state.analysisRun = { net: '+3V3' };
      window.__dcTest.syncDcBaselineButton();
    });
    assert.equal(await page.locator('#btnDcBaseline').isDisabled(), true);
    await page.evaluate(() => {
      window.__dcTest.state.analysisRun = null;
      window.__dcTest.syncDcBaselineButton();
    });

    // Pin baseline
    await page.locator('#btnDcBaseline').click();
    assert.equal(await page.locator('#btnDcBaseline').getAttribute('aria-pressed'), 'true');
    assert.equal(await page.locator('#dcBaselineBar').isVisible(), true);
    assert.equal(await page.locator('#dcBaselineWarn').isVisible(), false);
    assert.equal(await page.locator('#btnDcBaselineRepin').isVisible(), false);
    const barText = await page.locator('#dcBaselineSummary').textContent();
    assert.ok(
      barText.includes('+3V3') &&
        barText.includes('1 oz 叠层') &&
        barText.includes('5.00 A') &&
        barText.includes('25 °C') &&
        barText.includes('不含地回路'),
    );

    // Ensure baseline snapshot does not retain heatmap grids
    const hasHeavy = await page.evaluate(() => Boolean(window.__dcTest.state.dcBaseline?.heatmaps));
    assert.equal(hasHeavy, false);

    // Re-solve with 2 oz stackup -> inline improved deltas on all 4 KPI cards, overview cards, and collapsed summary
    await page.evaluate(() => {
      document.getElementById('readinessStackupPreset').value = 'jlc_4l_2oz';
      window.__dcTest.setAnalysis({
        summary: {
          net: '+3V3', voltage_v: 3.3, current_a: 5.0, ambient_temp_c: 25,
          max_drop_mv: 42.6, peak_j_a_per_mm2: 38.2, peak_temp_c: 51.4, peak_temp_rise_c: 26.4,
          overloaded_vias_count: 0, coupled: true,
        },
        layers: ['TopLayer', 'BottomLayer'],
        heatmaps: [],
        patches: [],
      }, '+3V3', true);
    });
    for (const [cid, expected] of [
      ['kpiCardDrop', '-18.400 mV'],
      ['kpiCardJ', '-14.6 A/mm²'],
      ['kpiCardTmax', '-7.2 K'],
      ['kpiCardDeltaT', '-7.20 K'],
    ]) {
      const txt = await page.locator('#' + cid + ' .eds-quality.dir-improved').textContent();
      assert.ok(txt.includes(expected), cid + ' got ' + txt);
    }
    assert.equal(await page.locator('#edsInspectorBody .eds-quality.dir-improved').count(), 4);

    // Collapsed summary shows inline deltas
    await page.locator('#btnPhyKpiFold').click();
    assert.equal(await page.locator('#phyKpiCompactSummary .eds-quality.dir-improved').count(), 4);
    await page.locator('#btnPhyKpiExpand').click();

    // Thermal coupling disabled -> Tmax and DeltaT omit deltas cleanly without NaN
    await page.evaluate(() => {
      document.getElementById('chkCoupled').checked = false;
      window.__dcTest.setAnalysis({
        summary: {
          net: '+3V3', voltage_v: 3.3, current_a: 5.0, ambient_temp_c: 25,
          max_drop_mv: 42.6, peak_j_a_per_mm2: 38.2, peak_temp_c: null, peak_temp_rise_c: null,
          coupled: false,
        },
        layers: ['TopLayer'],
        heatmaps: [],
        patches: [],
      }, '+3V3', false);
    });
    assert.equal(await page.locator('#kpiCardDrop .eds-quality').count(), 1);
    assert.equal(await page.locator('#kpiCardTmax .eds-quality').count(), 0);
    assert.equal(await page.locator('#kpiCardDeltaT .eds-quality').count(), 0);
    assert.ok(!(await page.locator('#phyKpiStrip').textContent()).includes('NaN'));

    // Net mismatch -> incomparable chip, zero numeric deltas
    await page.evaluate(() => {
      document.getElementById('railSelect').value = '+5V0';
      document.getElementById('chkCoupled').checked = true;
      window.__dcTest.setAnalysis({
        summary: {
          net: '+5V0', voltage_v: 5.0, current_a: 2.0, ambient_temp_c: 25,
          max_drop_mv: 19.2, peak_j_a_per_mm2: 21.4, peak_temp_c: 39.5, peak_temp_rise_c: 14.5,
          coupled: true,
        },
        layers: ['TopLayer'],
        heatmaps: [],
        patches: [],
      }, '+5V0', true);
    });
    for (const cid of ['kpiCardDrop', 'kpiCardJ', 'kpiCardTmax', 'kpiCardDeltaT']) {
      assert.equal(await page.locator('#' + cid + ' .eds-quality').count(), 0);
      assert.equal(await page.locator('#' + cid + ' .chip-incomparable').isVisible(), true);
    }
    assert.equal(await page.locator('#dcBaselineWarn').isVisible(), true);
    assert.equal(await page.locator('#btnDcBaselineRepin').isVisible(), true);

    // Document identity check
    const sameDoc = await page.evaluate(() => window.__dcTest.shouldClearDcBaselineForBoard(
      { documentUuid: 'doc-uuid-1', projectUuid: 'proj-uuid-1' }, 'demo_power.epro2'
    ));
    const diffDoc = await page.evaluate(() => window.__dcTest.shouldClearDcBaselineForBoard(
      { documentUuid: 'doc-uuid-2', projectUuid: 'proj-uuid-1' }, 'other.epro2'
    ));
    assert.equal(sameDoc, false);
    assert.equal(diffDoc, true);

    // Click #btnDcBaseline again -> clears baseline, deltas, and summary bar immediately
    await page.locator('#btnDcBaseline').click();
    assert.equal(await page.evaluate(() => window.__dcTest.state.dcBaseline === null), true);
    assert.equal(await page.locator('#btnDcBaseline').getAttribute('aria-pressed'), 'false');
    assert.equal(await page.locator('#dcBaselineBar').isVisible(), false);
    assert.equal(await page.locator('#phyKpiStrip .eds-quality').count(), 0);
    assert.equal(await page.locator('#phyKpiStrip .chip-incomparable').count(), 0);
  } finally {
    await browser.close();
  }
})().catch((e) => { console.error(e); process.exitCode = 1; });
""")
