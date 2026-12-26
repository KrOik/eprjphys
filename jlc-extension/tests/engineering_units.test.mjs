import assert from 'node:assert/strict';
import { test, vi } from 'vitest';

test('heatmap pointer follows the sampled value and clears on missing copper', async () => {
  vi.stubGlobal('escapeHtml', String);
  const { updateLegendPointer } = await import('panel:units');
  const pointer = document.createElement('span');
  pointer.hidden = true;
  const overlay = { hm: {}, unit: 'mV', vmin: 3.2, vmax: 4.94 };
  vi.stubGlobal('$', id => id === 'legendPointer' ? pointer : null);
  vi.stubGlobal('state', { plotRect: { engine: { overlay } } });
  updateLegendPointer(4.69);
  assert.equal(pointer.hidden, false);
  assert.equal(pointer.style.getPropertyValue('--legend-position'), '85.63%');
  updateLegendPointer(4.94);
  assert.equal(pointer.style.getPropertyValue('--legend-position'), '100.00%');
  updateLegendPointer(null);
  assert.equal(pointer.hidden, true);
  Object.assign(overlay, { hm: { logScale: true }, vmin: 1, vmax: 100 });
  updateLegendPointer(10);
  assert.equal(pointer.style.getPropertyValue('--legend-position'), '50.00%');
  overlay.vmax = 1;
  updateLegendPointer(1);
  assert.equal(pointer.style.getPropertyValue('--legend-position'), '0.00%');
  vi.unstubAllGlobals();
});

test('engineering readouts and form round trip', async () => {
  vi.stubGlobal('escapeHtml', String);
  const { EDS, renderKpis, scalarPlot, GndCharts, helpers } = await import('panel:units');
  const { cursor, formValue, nativeValue } = helpers;
  assert.equal(EDS.currents([.002,.4]),'2.00 / 400.00 mA');
  assert.equal(EDS.currents([.002,2]),'0.002 / 2.00 A');
  assert.equal(EDS.currents([.000003]),'3.00 µA');
  assert.equal(EDS.inductance(.25),'250.00 pH');
  assert.equal(EDS.frequency(1250000),'1.25 MHz');
  assert.equal(EDS.frequency(0),'DC (0 Hz)');
  assert.equal(EDS.frequency(5e8),'500 MHz');
  assert.equal(EDS.frequency(2.5e9),'2.5 GHz');
  const cards = {}, labels = {legendMin:{},legendMax:{}};
  vi.stubGlobal('$', id => labels[id] || (id.startsWith('kpiCard') ? {} : null));
  vi.stubGlobal('fmtNum', EDS.reading);
  vi.stubGlobal('AppStore', {get: () => ({freshness:{}, revision:{}})});
  vi.spyOn(EDS, 'MetricAtom').mockImplementation(options => {
    cards[options.id] = options;
    return '';
  });
  const state = {activeMode:'drop_mv',analysis:{summary:{
    voltage_drop_pct:2.5,max_drop_mv:25,peak_j_a_per_mm2:55,
    peak_temp_c:55,peak_temp_rise_c:30,ambient_temp_c:25
  }}};
  const getActiveDesignRules = () => ({
    dropWarnPct:2,dropErrorPct:4,jWarnAMm2:40,jErrorAMm2:50,
    tempWarnC:50,tempErrorC:60,tempRiseWarnC:10,tempRiseErrorC:20
  });
  vi.stubGlobal('state', state);
  vi.stubGlobal('getActiveDesignRules', getActiveDesignRules);
  renderKpis();
  scalarPlot({drop_mv:[0,.002]});
  assert.equal(cards.kpiCardDrop.severity,'warn');
  assert.equal(cards.kpiCardJ.severity,'fail');
  assert.match(cards.kpiCardJ.subtext,/50 A\/mm²/);
  assert.equal(cards.kpiCardTmax.severity,'warn');
  assert.equal(cards.kpiCardDeltaT.severity,'fail');
  assert.equal(cards.kpiCardDeltaT.unit,'K');
  assert.equal(labels.legendMax.textContent,'0.002 mV');
  assert.equal(EDS.reading(-.00045,2),'-0.00045');

  for(const [key,raw,ui] of [['resistance_ohm',.05,50],['load_line_ohm',.002,2],
    ['frequency_hz',500000,500],['loop_bandwidth_hz',12500,12.5],['f_max_hz',1e9,1000],
    ['f_min_hz',100,100]]) {
    assert.equal(formValue(key,raw),ui);
    assert.equal(nativeValue(key,ui),raw);
  }

  const el={};
  let html,lastOpts;
  vi.spyOn(GndCharts, 'mount').mockImplementation((_,draw)=>{
    html=draw(opts=>{lastOpts=opts; return GndCharts.render(opts);});
  });
  const values=[.001,null,.003];
  cursor(el,[1000,2000,3000],true,2,chart=>chart([['Z',values],['目标',[.004,.004,.004]]],'Ω'));
  assert.equal(lastOpts.xUnit,'Hz');
  assert.match(html,/3.00 mΩ/);
  assert.match(html,/4.00 mΩ/);
  assert.deepEqual(values,[.001,null,.003]);
  cursor(el,[0,.002,.004],false,2,chart=>chart([['阶跃',[0,.01,.02]]],'A'));
  assert.match(html,/20.00 mA/);
  assert.equal(lastOpts.xUnit,'ns');
  assert.equal(lastOpts.xValues[2],4);
});
