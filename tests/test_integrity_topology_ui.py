"""Exercise topology-driven PI selections and their submitted values in a browser."""

import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.browser


@pytest.fixture
def pi_page():
    pw = pytest.importorskip("playwright.sync_api")
    src = Path(__file__).resolve().parents[1] / "jlc-extension/iframe/src/js"
    with pw.sync_playwright() as engine:
        exe = os.getenv("CHROMIUM_PATH") or engine.chromium.executable_path
        if not Path(exe).exists():
            pytest.skip("Chromium unavailable")
        browser = engine.chromium.launch(executable_path=exe)
        page = browser.new_page()
        page.set_default_timeout(2500)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_content('<button data-integrity-open="zprofile">open</button>')
        page.add_style_tag(path=src.parent / "css/integrity.css")
        page.add_script_tag(
            content="""
          const $ = id => document.getElementById(id);
          const escapeHtml = v => String(v).replaceAll('&','&amp;').replaceAll('"','&quot;');
          const state = {boardToken:'pcb', intentData:{
            loads:[{refdes:'U2',net:'3V3',current_a:0.3}],analysis:{
            inference:{primary_probe:['3V3','U2']},
            switchers:[{net:'SW1',vin_v:12},{net:'SW2',vin_v:5}],
            victims:['ADC','CLK']}}};
          const EpTelemetry={trackPrimaryAction(){}}, IntegrityView={mount(){}};
          const saveIntentToBridge=async()=>{window.saved=structuredClone(state.intentData)};
          const PerformanceGuard={confirmBeforeSolve:async()=>({ok:true,allowed:true}),
            beginPerfTask:()=>()=>{},applyPayload:p=>p,mergeRequestOptions:o=>o};
          window.calls=0;
          const bridgeRequest=async(url,method,body)=>{
            if (url.endsWith('extract')) window.calls++;
            if (body.board_token==='offline') throw Error('no topology');
            if (body.board_token==='slow') await new Promise(r=>window.finishTopology=r);
            if (url.endsWith('extract')) return window.board || {
              nodes:[{refdes:'U1',model:'LD1117',category_zh:'线性稳压器',package:'SOT-223'},
                {refdes:'U2',model:'ESP32-C3'},...Array.from({length:250},(_,i)=>({refdes:'R'+i}))],
              power_tree:[{rail_net:'5V',feeder_ref:'J1',feeder_kind:'connector',load_refs:['U1']},
                {rail_net:'3V3',parent_rail_net:'5V',feeder_ref:'U1',feeder_kind:'ldo',
                 load_refs:['U2'],nominal_voltage_v:3.3,decoupling_cap_refs:['C2']}],
              net_directory:{'5V':{pins:['J1.1','U1.1']},'3V3':{pins:['U1.2','U2.1','C2.1']},
                ADC:{pins:['R1.1']},CLK:{},SW1:{},SW2:{},GND:{net_class:'ground'}}
            };
            if (body.action==='hydrate') return {board_token:'pcb',intent:window.imported};
            window.sent=body.config;
            if (window.solveError) throw window.solveError;
            return {board_token:body.board_token,...window.result};
          };
        """
        )
        for script in ("topology_workbench.js", "integrity_panel.js"):
            page.add_script_tag(path=src / script)
        yield page
        browser.close()
        assert not errors


def test_integrity_topology_pickers(pi_page):
    page = pi_page
    page.click("[data-integrity-open]")
    assert page.input_value("[name=load_ref]") == "U2"
    assert page.input_value("[name=source_ref]") == "U1"
    assert page.locator("[name=net] optgroup").evaluate_all("els=>els.map(e=>e.label)") == [
        "智能识别",
        "其他",
    ]
    assert page.input_value("[data-pi-profile]") == "auto"
    assert page.locator("[data-pi-profile] option").all_text_contents() == [
        "智能识别",
        "通用",
        "负载",
        "高功率",
    ]
    assert page.input_value("[name=step_a]") == "0.15"
    assert page.input_value("[name=total_tolerance]") == "165"
    assert "ESP32-C3" in page.inner_text("[data-pi-overview]")
    assert "LD1117" in page.inner_text("[data-pi-overview]")
    assert page.locator("[data-load-k=refdes]").count() == 1
    assert page.locator("[data-reg-k=refdes]").count() == 2
    assert page.input_value("[data-reg-i='1'][data-reg-k=input_net]") == "5V"
    assert page.input_value("[data-reg-i='1'][data-reg-k=output_net]") == "3V3"
    assert page.input_value("[data-cap-k=ref]") == "C2"
    page.click("[data-intent-drawer] > summary")
    assert page.is_visible("[data-cap-k=ref]")
    assert page.input_value("[data-cap-k=c_nf]") == ""
    page.hover("[data-reg-i='1'][data-reg-k=kind]")
    assert "LD1117" in page.inner_text("[data-pi-detail]")
    assert "SOT-223" in page.inner_text("[data-pi-detail]")
    page.focus("[data-load-k=refdes]")
    assert "ESP32-C3" in page.inner_text("[data-pi-detail]")
    page.click(".pi-run")
    assert not page.evaluate("'C2' in sent.intent.models.capacitors")
    page.click("[data-close]")
    page.click("[data-integrity-open]")
    assert page.evaluate("calls") == 1
    page.click("[data-pi-refresh]")
    assert page.evaluate("calls") == 2
    page.click("[data-close]")
    page.evaluate("state.boardReadVersion=1")
    page.click("[data-integrity-open]")
    assert page.evaluate("calls") == 3
    page.fill("[name=step_a]", "0.07")
    page.select_option("[data-pi-profile]", "auto")
    assert page.input_value("[name=step_a]") == "0.07"
    page.click("[data-auto-banner] button")
    page.select_option("[data-pi-profile]", "general")
    assert page.input_value("[data-load-k=current_a]") == "0.5"
    page.select_option("[data-pi-profile]", "load")
    page.click(".pi-run")
    assert page.evaluate("sent.intent.loads[0].current_a") == 2
    assert page.evaluate("sent.step_a") == 1
    assert page.input_value("[name=total_tolerance]") == "165"
    before = page.input_value("[name=advanced]")
    page.select_option("[data-pi-profile]", "high")
    assert "不推荐" in page.inner_text(".pi-risk")
    page.click(".pi-risk [value=cancel]")
    assert page.input_value("[name=advanced]") == before
    assert page.input_value("[data-pi-profile]") == "load"
    page.select_option("[data-pi-profile]", "high")
    page.click(".pi-risk [value=accept]")
    page.wait_for_function("document.querySelector('[name=step_a]').value==='3'")
    page.click(".pi-run")
    assert page.evaluate("sent.intent.loads[0].current_a") == 6
    page.select_option("[data-pi-profile]", "auto")
    assert page.input_value("[data-load-k=current_a]") == "0.3"
    page.click("[data-auto-banner] button")
    page.select_option("[name=net]", "5V")
    assert page.input_value("[name=load_ref]") == "U1"
    assert page.input_value("[name=source_ref]") == "J1"
    page.click("[data-analysis=margins]")
    assert page.input_value("[name=total_tolerance]") == "250"
    assert "LD1117" in page.inner_text("[data-pi-overview]")
    page.click("[data-intent-drawer] > summary")
    page.fill("[data-cap-k=c_nf]", "100")
    page.click(".pi-run")
    assert page.evaluate("sent.intent.models.capacitors.C2.nominal_f") == pytest.approx(1e-7)
    assert page.evaluate("window.sent?.source_ref") == "J1"
    page.click("[data-analysis=crosstalk]")
    page.select_option("[name=switch_net]", "SW2")
    assert page.input_value("[name=vin_v]") == "5"
    page.select_option("[data-pi-profile]", "load")
    page.click(".pi-run")
    assert page.evaluate("sent.switchers.map(x=>x.net)") == ["SW2", "SW1"]
    assert page.evaluate("sent.switchers[0].current_a") == 2
    assert page.evaluate("sent.switchers[0].frequency_hz") == 500000
    assert page.evaluate("sent.victims") == ["ADC", "CLK"]
    page.click("[data-auto-banner] button")
    assert page.input_value("[name=load_ref]") == "U2"
    page.click("[data-close]")
    page.evaluate("""() => {
          state.boardToken='slow';
          state.intentData={rails:[{net:'5V',load_refs:['U1']},{net:'3V3',load_refs:['U2']}]};
        }""")
    page.click("[data-integrity-open]")
    page.select_option("[name=net]", "3V3")
    page.select_option("[name=load_ref]", "U1")
    page.evaluate("finishTopology()")
    assert page.input_value("[name=load_ref]") == "U1"
    page.click("[data-close]")
    page.evaluate("state.boardToken='offline'")
    page.click("[data-integrity-open]")
    assert "拓扑暂不可用" in page.inner_text("[data-auto-banner]")
    assert page.input_value("[name=net]") == "5V"
    assert page.input_value("[name=load_ref]") == "U1"


def test_pi_cap_values_without_edges(pi_page):
    page = pi_page
    page.evaluate("""() => {
      state.intentData.models={capacitors:{C3:{esr_ohm:0.02},C4:{nominal_f:1e-6}}};
      window.board={power_tree:[{rail_net:'3V3',feeder_ref:'U1',load_refs:['U2'],
        decoupling_cap_refs:['C1','C2','C3','C4','C5'],
        decoupling_cap_values:{C1:['容值:100nF;精度:±10%'],C2:['4u7'],C3:['22pF'],
                               C4:['10μF'],C5:['C0603']}}],net_directory:{'3V3':{}}};
    }""")
    page.click("[data-integrity-open]")
    page.click("[data-intent-drawer] > summary")
    page.wait_for_selector("[data-cap-del=C5]")
    values = page.evaluate("""() => Object.fromEntries(
        [...document.querySelectorAll('[data-cap-del]')]
        .map(b=>[b.dataset.capDel,b.closest('tr').querySelector('[data-cap-k=c_nf]').value]))""")
    assert values == {"C1": "100", "C2": "4700", "C3": "0.022", "C4": "1000", "C5": ""}
    page.click(".pi-run")
    caps = page.evaluate("sent.intent.models.capacitors")
    assert caps["C3"] == {"nominal_f": 22e-12, "esr_ohm": 0.02}
    assert "C5" not in caps


def test_pi_auto_import_and_editing(pi_page):
    page = pi_page
    page.evaluate("""() => {
      state.intentData={
        ambient_temp_c:-5,
        rails:[{net:'+3V3',load_refs:['LED1','U5','U6'],source_refs:['U1'],
                sink_currents:{LED1:0.02},max_current_a:0.62,sink_weights:{U5:2,U6:1}}],
        analysis:{inference:{primary_probe:['+3V3','LED1'],load_flow_a:{'5V':{U1:0.7}}},
                  thermal:{emissivity:0.81,h_conv_top_w_per_m2k:7,h_conv_bottom_w_per_m2k:7}}};
      window.board={
        nodes:[{refdes:'LED1',model:'Red LED'},{refdes:'U1',model:'AP2112K'},
               {refdes:'FB1',resistance_ohm:0.03},{refdes:'C1',value:'4.7µF'}],
        power_tree:[
          {rail_net:'5V',feeder_ref:'P1',feeder_kind:'connector',load_refs:['U1']},
          {rail_net:'+3V3',parent_rail_net:'5V',feeder_ref:'U1',feeder_kind:'ldo',
           load_refs:['LED1','U5','U6'],decoupling_cap_refs:['C1'],inductor_or_bead_refs:['FB1']},
          {rail_net:'AVDD',parent_rail_net:'+3V3',feeder_ref:'FB1',feeder_kind:'filter_switch'}],
        net_directory:{'5V':{pins:['P1.1','U1.1']},'+3V3':{pins:['U1.2','C1.1','FB1.1','LED1.1']},
                       AVDD:{pins:['FB1.2']},GND:{net_class:'ground',pins:['C1.2']},DATA:{pins:['C8.1']}}};
    }""")
    page.click("[data-integrity-open]")
    page.click("[data-analysis=margins]")
    assert page.input_value("[name=load_ref]") == "LED1"
    assert page.input_value("[name=source_ref]") == "U1"
    assert page.input_value("[name=ambient_temp_c]") == "-5"
    assert page.input_value("[name=emissivity]") == "0.81"
    assert page.input_value("[name=h_conv_w_m2k]") == "7"
    assert page.input_value("[data-sl-k=refdes]") == "FB1"
    assert page.input_value("[data-sl-k=resistance_ohm]") == "30"
    assert page.input_value("[data-cap-k=c_nf]") == "4700"
    assert page.locator("[data-cap-k=ref]").count() == 1
    page.hover("[name=load_ref]")
    assert "Red LED" in page.inner_text("[data-pi-detail]")
    page.click(".pi-run")
    assert page.evaluate("sent.intent.loads.map(r=>[r.refdes,r.current_a])") == [
        ["LED1", 0.02],
        ["U5", 0.4],
        ["U6", 0.2],
    ]
    assert page.evaluate("sent.intent.ambient_temp_c") == -5
    assert page.evaluate("sent.intent.loads[0].load_step.step_a") == 0.01
    assert page.evaluate("!sent.intent.loads[1].load_step")
    assert page.evaluate("sent.intent.series_links[0].resistance_ohm") == 0.03
    assert page.evaluate("sent.intent.models.capacitors.C1.nominal_f") == pytest.approx(4.7e-6)
    assert page.evaluate("state.intentData.loads===undefined")
    page.fill("[name=ambient_temp_c]", "35")
    page.click("[data-intent-drawer] > summary")
    page.fill("[data-load-i='0'][data-load-k=current_a]", "0.033")
    page.click("[data-cap-del=C1]")
    page.select_option("[data-pi-profile]", "load")
    page.click("[data-pi-refresh]")
    assert page.input_value("[name=ambient_temp_c]") == "35"
    assert page.locator("[data-cap-k=ref]").count() == 0
    assert page.locator("[data-load-k=refdes]").count() == 3
    page.click("[data-save]")
    assert page.evaluate("saved.loads.find(r=>r.refdes==='LED1').current_a") == 0.033
    assert page.evaluate("saved.ambient_temp_c") == 35
    assert page.evaluate("saved.analysis.thermal.emissivity") == 0.81
    assert page.evaluate("saved.models.capacitors") == {}


def test_pi_switchers_and_auto_scan(pi_page):
    page = pi_page
    page.evaluate("""() => {
      state.intentData={};
      window.board={
        nodes:[{refdes:'U1',model:'TPS54331'}],
        power_tree:[{rail_net:'12V',feeder_ref:'P1',feeder_kind:'connector',load_refs:['U1']},
          {rail_net:'3V3',parent_rail_net:'12V',feeder_ref:'U1',feeder_kind:'buck_boost',
           inductor_or_bead_refs:['L1'],load_refs:['U2']}],
        net_directory:{'12V':{pins:['P1.1','U1.1']},'3V3':{pins:['L1.2','U2.1']},
            SW:{pins:['U1.2','L1.1']},GND:{net_class:'ground'},ADC:{},CLK:{}}};
      window.result={noise:{sources:[{net:'SW',victims:[{net:'ADC'}]}]}};
    }""")
    page.click("[data-integrity-open]")
    page.click("[data-analysis=crosstalk]")
    assert page.input_value("[name=switch_net]") == "SW"
    assert page.input_value("[name=vin_v]") == "12"
    assert page.input_value("[name=vout_v]") == "3.3"
    assert page.input_value("[data-sw-k=frequency_hz]") == "500"
    assert page.locator("[data-sl-k=refdes]").count() == 0
    assert page.locator("[data-vic-k=net]").count() == 0
    page.fill("[name=current_a]", "1.3")
    page.fill("[name=frequency_hz]", "350")
    page.select_option("[data-pi-profile]", "load")
    page.click(".pi-run")
    assert page.evaluate("sent.switchers[0].frequency_hz") == 350000
    assert page.evaluate("sent.switchers[0].current_a") == 1.3
    assert page.input_value("[data-vic-k=net]") == "ADC"
    assert page.input_value("[name=victim_net]") == "ADC"
    assert page.evaluate("sent.intent.regulators[1].phases[0].refdes") == "L1"


def test_pi_import_and_pin_currents(pi_page):
    page = pi_page
    page.evaluate("""() => {
      state.intentData={rails:[{net:'3V3',sink_currents:{'U2.1':0.2,'U2.2':0.3}}]};
      window.imported={ambient_temp_c:44,
        loads:[{net:'3V3',refdes:'U2',confirmed:true,current_a:0.7,
        load_step:{step_a:0.04,slew_a_per_us:0.7},total_tolerance:['2%','3%']}],
        models:{capacitors:{C2:{nominal_f:1e-6,esr_ohm:0.03}}},analysis:{receivers:{ADC:{family:'analog'}}}};
    }""")
    page.click("[data-integrity-open]")
    assert page.input_value("[data-load-k=current_a]") == "0.5"
    page.select_option("[data-pi-profile]", "load")
    page.click(".pi-run")
    assert page.evaluate("sent.intent.loads[0].pin_groups.map(g=>g.current_a)") == [0.8, 1.2]
    page.select_option("[data-pi-profile]", "auto")
    page.set_input_files(
        "[data-model-files]",
        {"name": "intent.json", "mimeType": "application/json", "buffer": b"{}"},
    )
    page.wait_for_function("document.querySelector('[name=ambient_temp_c]').value==='44'")
    assert page.input_value("[name=step_a]") == "0.04"
    assert page.input_value("[name=total_tolerance]") == ""
    assert page.input_value("[data-cap-k=c_nf]") == "1000"
    assert page.input_value("[data-vic-k=family]") == "analog"
    page.select_option("[data-pi-profile]", "load")
    page.click("[data-analysis=margins]")
    page.click(".pi-run")
    assert page.evaluate("sent.intent.loads[0].current_a") == 0.7
    assert page.evaluate("sent.intent.loads[0].load_step.step_a") == 0.04
    assert page.evaluate("sent.intent.loads[0].total_tolerance") == ["2%", "3%"]
    assert page.evaluate("!('total_tolerance' in sent)")


def test_pi_repeating_current(pi_page):
    page = pi_page
    page.evaluate("""() => {
      const load_refs=Array.from({length:9},(_,i)=>'U'+(i+2));
      state.intentData={rails:[{net:'3V3',max_current_a:5,load_refs}]};
    }""")
    page.click("[data-integrity-open]")
    page.click("[data-analysis=margins]")
    inputs = page.locator("[data-load-k=current_a]")
    values = inputs.evaluate_all("els=>els.map(el=>el.valueAsNumber)")
    assert len(values) == 9
    assert sum(values) == pytest.approx(5, abs=1e-14)
    assert all(round(v, 6) == v for v in values)
    page.click("[data-intent-drawer] > summary")
    inputs.first.fill("1.23456789e-7")
    page.click(".pi-run")
    assert page.evaluate("sent.intent.loads[0].current_a") == 1.23456789e-7


def test_pi_sweep_restoring_effective_defaults_restores_export(pi_page):
    page = pi_page
    page.evaluate("IntegrityView.mount=()=>({setStale:value=>window.stale=value})")
    page.click("[data-integrity-open]")
    page.click(".pi-run")
    export = page.locator("[data-export]")
    assert export.is_enabled()
    for key, changed, default in (
        ("f_max_hz", "200", "1000"),
        ("f_min_hz", "1000", "100"),
        ("n_points", "41", "1401"),
    ):
        field = page.locator(f"[name={key}]")
        assert field.input_value() == ""
        field.fill(changed)
        assert export.is_disabled() and page.evaluate("!!window.stale")
        field.fill("")
        assert export.is_enabled() and page.evaluate("window.stale===null")
        field.fill(default)
        assert export.is_enabled()
        field.fill("")
    page.fill("[name=step_a]", "0.5")
    page.fill("[name=f_max_hz]", "200")
    page.fill("[name=f_max_hz]", "")
    assert export.is_disabled()


def test_pi_native_sweep_preserves_imported_point_density(pi_page):
    page = pi_page
    page.evaluate("""Object.assign(state.intentData.analysis,
      {frequency_hz:[333,3e6],points_per_decade:12.75})""")
    page.click("[data-integrity-open]")
    count = page.locator("[name=n_points]")
    original = count.input_value()
    assert original == "52"
    page.click(".pi-run")
    assert page.evaluate("sent.points_per_decade") == 12.75
    count.fill("41")
    assert page.is_disabled("[data-export]")
    count.fill(original)
    assert page.is_enabled("[data-export]")
    page.click(".pi-run")
    assert page.evaluate("sent.points_per_decade") == 12.75
    assert page.evaluate("sent.frequency_hz") == [333, 3e6]
    assert page.evaluate("!('n_points' in sent)")


def test_pi_structured_draft_does_not_expand_indirect_topology_loads(pi_page):
    page = pi_page
    page.evaluate("""() => {
      state.intentData.analysis.inference.method='auto_power_v1';
      state.intentData.regulators=[{refdes:'U1',output_net:'3V3',kind:'source',voltage_v:3.3}];
      window.board={
        nodes:[{refdes:'LED1'},{refdes:'U2'},{refdes:'U1'}],
        power_tree:[
          {rail_net:'3V3',feeder_ref:'U1',feeder_kind:'connector',load_refs:['LED1','U2']},
          {rail_net:'5V',feeder_ref:'J1',feeder_kind:'connector',load_refs:['U3']}],
        net_directory:{'3V3':{pins:['U1.2','U2.1']},'5V':{pins:['J1.1','U3.1']},
          ANODE:{pins:['R1.1','LED1.1']},GND:{net_class:'ground'}}};
    }""")
    page.click("[data-integrity-open]")
    assert page.input_value("[name=load_ref]") == "U2"
    assert not page.locator("[name=load_ref] optgroup[label=智能识别] option[value=LED1]").count()
    page.click("[data-intent-drawer] > summary")
    page.click("[data-pi-pending] > summary")
    assert "LED1 · 本网络没有该位号的直连焊盘" in page.inner_text("[data-pi-pending]")
    assert "U3 · 上游路径待核对" in page.inner_text("[data-pi-pending]")
    page.fill("[data-load-k=current_a]", "0.267")
    page.click(".pi-run")
    assert page.evaluate("sent.intent.regulators.map(x=>x.refdes)") == ["U1"]
    assert page.evaluate("sent.intent.loads.map(x=>[x.refdes,x.current_a])") == [["U2", 0.267]]


def test_pi_distinguishes_grid_and_loop_errors_from_earlier_engines(pi_page):
    page = pi_page
    page.click("[data-integrity-open]")
    page.click("[data-analysis=margins]")
    page.evaluate("""window.solveError={
      message:'检查参数填写有误',error_code:'INVALID_PARAM',
      technical_detail:'Grid size 12x173x242=502392 exceeds max_grid_cells=500000.'}""")
    page.click(".pi-run")
    status = page.locator(".pi-status")
    assert all(value in status.inner_text() for value in ("502392", "500000", "增大网格步长"))
    page.evaluate("""window.solveError.technical_detail=
        'DISCONNECTED or stale hot loop. Regenerate the intent draft.'""")
    page.click(".pi-run")
    assert "重新识别" in status.inner_text() and "网格" not in status.inner_text()
    page.evaluate("window.solveError={error_code:'PI_PROBE_MISMATCH',user_message:'请核对电源树'}")
    page.click(".pi-run")
    assert status.inner_text() == "请核对电源树"
    assert page.is_disabled("[data-export]")
