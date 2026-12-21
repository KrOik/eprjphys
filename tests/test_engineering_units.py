"""Unit contracts for the plugin, standalone PI report and bridge findings."""

import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from eprjphys.report.summary import describe_via
from eprjphys.server.http_bridge import _build_findings_list


@pytest.mark.parametrize(
    ("ambient", "peak", "expected"),
    [(10, 56, (46, 45, "K")), (50, 86, (86, 85, "°C")), (15, 41, (26, 25, "K"))],
)
def test_thermal_finding_compares_the_triggering_quantity(ambient, peak, expected):
    result = SimpleNamespace(
        thermal_result=SimpleNamespace(peak_temp_c=peak, hotspots=[], layer_names=[]),
        thermal_runaway_risk=False,
        peak_temp_rise_c=peak - ambient,
    )
    row = _build_findings_list(
        target_net="VCC", voltage_v=3.3, ambient_temp_c=ambient,
        hotspots=[], vias=[], splits=[], coupled_res=result,
    )[0]
    assert (row["measured"], row["limit"], row["unit"]) == expected
    assert " K" in row["limit_text"] and "°C" in row["limit_text"]


def test_via_text_uses_common_scale():
    row = describe_via(
        via_id="V1", net="VCC", x_mm=0, y_mm=0, start_layer="TopLayer",
        end_layer="BottomLayer", current_a=0.002, rated_current_a=0.4,
        utilization=0.005, status="OK", estimated_temp_rise_c=0,
        recommended_additional_vias=0, drill_mm=0.2,
    )
    assert "2 mA" in row["measured_text"] and "400 mA" in row["measured_text"]


def test_engineering_readouts_and_form_round_trip():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node required for frontend checks")
    root = Path(__file__).resolve().parents[1] / "jlc-extension/iframe/src/js"
    subprocess.run(
        [node, "-"], cwd=root, check=True, encoding="utf8",
        input=r"""
const assert = require('node:assert/strict');
const read = name => require('node:fs').readFileSync(name+'.js','utf8');
const escapeHtml = String;
const EDS = eval(read('components')+'\nEDS');
assert.equal(EDS.currents([.002,.4]),'2.00 / 400.00 mA');
assert.equal(EDS.currents([.002,2]),'0.002 / 2.00 A');
assert.equal(EDS.currents([.000003]),'3.00 µA');
assert.equal(EDS.inductance(.25),'250.00 pH');
assert.equal(EDS.frequency(1250000),'1.25 MHz');
assert.equal(EDS.frequency(0),'DC (0 Hz)');
assert.equal(EDS.frequency(5e8),'500 MHz');
assert.equal(EDS.frequency(2.5e9),'2.5 GHz');
const heat = read('physics_heatmap');
const cards = {}, labels = {legendMin:{},legendMax:{}};
const $ = id => labels[id], fmtNum = EDS.reading, colorRamp = () => {};
const state = {activeMode:'drop_mv',analysis:{summary:{
  voltage_drop_pct:2.5,max_drop_mv:25,peak_j_a_per_mm2:55,
  peak_temp_c:55,peak_temp_rise_c:30,ambient_temp_c:25
}}};
const mountMetricCard = (id,options) => cards[id] = options;
const buildActiveProvenance = () => ({}), getActiveHeatmap = () => null;
const getActiveDesignRules = () => ({
  dropWarnPct:2,dropErrorPct:4,jWarnAMm2:40,jErrorAMm2:50,
  tempWarnC:50,tempErrorC:60,tempRiseWarnC:10,tempRiseErrorC:20
});
eval(heat.slice(0,heat.indexOf('function buildActiveProvenance')) +
  heat.slice(heat.indexOf('function renderKpis'),heat.indexOf('function legacyTabStats')) +
  heat.slice(heat.indexOf('function scalarPlot'),
    heat.indexOf('function drawRefinementBoxesOverlay')) +
  'renderKpis(); scalarPlot({drop_mv:[0,.002]});');
assert.equal(cards.kpiCardDrop.severity,'warn');
assert.equal(cards.kpiCardJ.severity,'fail');
assert.match(cards.kpiCardJ.subtext,/50 A\/mm²/);
assert.equal(cards.kpiCardTmax.severity,'warn');
assert.equal(cards.kpiCardDeltaT.severity,'fail');
assert.equal(cards.kpiCardDeltaT.unit,'K');
assert.equal(labels.legendMax.textContent,'0.002 mV');
assert.equal(EDS.reading(-.00045,2),'-0.00045');
const panel = read('integrity_panel');
eval(panel.slice(panel.indexOf('const displayFactors'),panel.indexOf('const sourceFields')) + `
  for(const [key,raw,ui] of [['resistance_ohm',.05,50],['load_line_ohm',.002,2],
    ['frequency_hz',500000,500],['loop_bandwidth_hz',12500,12.5],['f_max_hz',1e9,1000],
    ['f_min_hz',100,100]]) {
    assert.equal(formValue(key,raw),ui);
    assert.equal(nativeValue(key,ui),raw);
  }
`);
const GndCharts = eval(read('gnd_charts')+'\nGndCharts');
const cursor = eval(read('integrity')
  .replace('return {mount};','return {mount,cursor};')+'\nIntegrityView.cursor');
const slider={},output={};
const el={querySelector:s=>s==='output'?output:slider};
let html;
GndCharts.mount=(_,draw)=>{html=draw(GndCharts.render)};
const values=[.001,null,.003];
cursor(el,[1000,2000,3000],true,2,chart=>chart([['Z',values],['目标',[.004,.004,.004]]],'Ω'));
assert.equal(output.textContent,'3 kHz');
assert.match(html,/3.00 mΩ/);
assert.match(html,/4.00 mΩ/);
assert.deepEqual(values,[.001,null,.003]);
cursor(el,[0,.002,.004],false,2,chart=>chart([['阶跃',[0,.01,.02]]],'A'));
assert.match(html,/20.00 mA/);
assert.match(output.textContent,/4.00000 ns/);
""",
    )
