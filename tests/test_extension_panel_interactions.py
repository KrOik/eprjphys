"""Exercise unit edits, topology parameters and review navigation in the assembled panel."""

import json
import os
import runpy
from pathlib import Path

import pytest

from test_schematic_pinout import _http_json, _running_bridge

pytestmark = [pytest.mark.browser, pytest.mark.integration]

ROOT = Path(__file__).resolve().parents[1]
TOPOLOGY = "/api/v1/topology/extract"
DIFF = "/api/v1/vcs/diff"


@pytest.fixture(scope="module")
def browser():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as driver:
        channel = os.getenv("EPRJPHYS_PLAYWRIGHT_CHANNEL")
        if not channel and not Path(driver.chromium.executable_path).exists():
            channel = "chrome"
        try:
            instance = driver.chromium.launch(channel=channel)
        except pw.Error as exc:
            if "Executable doesn't exist" in str(exc) or "not found" in str(exc):
                pytest.skip("Chrome unavailable")
            raise
        yield instance
        instance.close()


@pytest.fixture
def panel(browser, tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    build = runpy.run_path(str(ROOT / "jlc-extension/build_iframe.py"))
    html = build["assemble"]().replace(
        "EngineController.init();",
        "window.testPanel={state, Router, AppStore, TopologyWorkbench, PhysicsPanel};"
        "state.connected=true;",
    )
    errors = []
    with _running_bridge(tmp_path) as base:
        page = browser.new_page(viewport={"width": 1640, "height": 1020})
        page.set_default_timeout(6000)
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.add_init_script(f"""
            localStorage.setItem('eprjphys_bridge_url', '{base}');
            localStorage.setItem('eprjphys_auto_analyze_on_load', '0');
            localStorage.setItem('eprjphys.physicsPanel', 'advanced');
            localStorage.setItem('eprjphys_spotlight_physics_v1', '1');
        """)

        def serve_panel(route):
            url = route.request.url
            if url == base + "/":
                route.fulfill(content_type="text/html; charset=utf-8", body=html)
            elif url == base + TOPOLOGY:
                route.continue_()
            else:
                route.abort()

        page.route("**/*", serve_panel)
        page.goto(base + "/")
        page.wait_for_function("Boolean(window.testPanel)")
        yield page, base
        page.close()
    assert not errors


def test_dimension_suffix_changes_only_edited_axis(panel):
    page, _ = panel
    page.evaluate("""() => {
      testPanel.state.pcbScene = {bbox_mm:[-1, -2, 119, 83], layers:[], board_name:'Fixture'};
      AboutScalePreview.open();
    }""")
    width = page.locator("#inputWidthMm")
    height = page.locator("#inputHeightMm")
    unit = page.locator("#spUnitSelect")

    def dimensions():
        return page.evaluate("""() => {
          const {rawW, rawH, rawScene} = AboutScalePreview.getState();
          return [rawW, rawH, rawScene.bbox_mm];
        }""")

    for field, value, w, h in (
        (width, "2000mil", 50.8, 85),
        (height, "2in", 120, 50.8),
        (width, "4cm", 40, 85),
        (height, "52.4x20.3mm", 52.4, 20.3),
    ):
        page.click("#btnPresetCurrent")
        assert [width.input_value(), height.input_value()] == ["120", "85"]
        field.fill(value)
        field.press("Enter")
        assert dimensions() == [w, h, [0, 0, w, h]]
        assert unit.input_value() == "mm"
        assert [float(width.input_value()), float(height.input_value())] == [w, h]

    # Switching display units may round the input, but must never feed it back into geometry.
    unit.select_option("in")
    for value, expected in (("1.234cm", 12.34), ("0", 12.34), ("bad", 12.34)):
        width.fill(value)
        width.press("Tab")
        assert dimensions()[:2] == [expected, 20.3]
    width.focus()
    width.evaluate("""input => {
      const data = new DataTransfer();
      data.setData('text/plain', '1in × 8cm');
      input.dispatchEvent(new ClipboardEvent('paste', {clipboardData:data, cancelable:true}));
    }""")
    assert [width.input_value(), height.input_value()] == ["2.54", "8"]
    assert dimensions()[:2] == [25.4, 80]
    # A narrow live board must not be enlarged by the manual editor's 5 mm minimum.
    page.evaluate("testPanel.state.pcbScene.bbox_mm = [0, 0, 100, 3.25]")
    page.click("#btnPresetCurrent")
    width.fill("12.345mm")
    width.press("Enter")
    assert dimensions() == [12.345, 3.25, [0, 0, 12.345, 3.25]]


def test_topology_radius_requeries_same_endpoints_and_exports_updated_graph(panel):
    page, base = panel
    board = ROOT / "tests/fixtures/public/mini_4layer.eprj3/PCB/board.epcb2"
    status, info = _http_json(
        base + "/api/v1/inspect",
        method="POST",
        body=board.read_bytes(),
        headers={"X-Filename": board.name},
    )
    assert status == 200
    page.evaluate("token => testPanel.state.boardToken=token", info["board_token"])
    page.click("#btnRailTools")
    page.click('#edsToolsPopover [data-tool-view="topology"]')
    with page.expect_response(base + TOPOLOGY) as first:
        page.click("#btnTopoExtract")
    assert first.value.json()["decap_proximity_mm"] == 10
    page.click('#topoModes [data-mode="query"]')
    page.fill("#topoFromSelect", "J1")
    page.select_option("#topoToSelect", "U1")
    page.check("#topoPowerQuery")
    with page.expect_response(base + TOPOLOGY) as query:
        page.click("#topoQuery [type=submit]")
    assert query.value.json()["query_paths"]
    radius = page.locator("#topoDecapRadiusMm")

    def is_query(response):
        return response.url == base + TOPOLOGY and response.request.post_data_json.get("query_only")

    for value, expected, local in (("0.5", 0.5, []), ("100", 100, ["C1"]), ("", 10, ["C1"])):
        radius.fill(value)
        assert page.is_disabled("#btnTopoExport")
        with page.expect_response(is_query) as updated:
            radius.press("Enter" if value == "100" else "Tab")
        request = updated.value.request.post_data_json
        assert (request["from_ref"], request["to_ref"]) == ("J1", "U1")
        assert request.get("decap_proximity_mm", 10) == expected
        assert updated.value.json()["cache_hit"]
        assert (
            page.evaluate("""async () => {
          const {TopologyWorkbench, state} = testPanel;
          return (await TopologyWorkbench.forIntegrity(state.boardToken)).decap_proximity_mm;
        }""")
            == 10
        )
        with page.expect_download() as download:
            page.click("#btnTopoExport")
            page.click("#btnTopoExportJson")
        report = json.loads(download.value.path().read_text(encoding="utf-8-sig"))
        assert report["decap_proximity_mm"] == expected
        node = next(n for n in report["nodes"] if n["refdes"] == "U1")
        assert node["local_decoupling_refs"] == local
    radius.fill("0.4")
    radius.press("Tab")
    assert page.is_disabled("#btnTopoExport")
    radius.fill("10")
    radius.press("Tab")
    assert page.is_enabled("#btnTopoExport")


@pytest.mark.parametrize("existing_diff", [False, True])
def test_analytics_routes_one_diff_and_supersedes_a_pending_pair(panel, existing_diff):
    page, base = panel
    pending = []
    calls = []

    def compare(route):
        calls.append(route.request.post_data_json)
        if len(calls) == 1:
            pending.append(route)
        else:
            route.fulfill(json={"summary": {"total_changes": 3}, "ecn_items": []})

    page.route(base + DIFF, compare)
    page.evaluate(
        """existing => {
      const {state, AppStore, Router, PhysicsPanel} = testPanel;
      PhysicsPanel.setMode('standard');
      const a = {commit_id:'abc12345', message:'First', parent_ids:[]};
      const b = {commit_id:'def67890', message:'Second', parent_ids:[a.commit_id]};
      Object.assign(state.vcs,{
        initialized:true, repoRoot:'fixture', branch:'main', boardPath:'test.epro2',
        commits:[b,a], headCommit:b, boardStatus:{state:'clean'},
        diffBaseRef:'HEAD',diffHeadRef:'__WORKDIR__',
        diffData:existing ? {summary:{total_changes:9}, ecn_items:[]} : null,
        ledger:[a,b].map((row,i)=>({
          commit_id:row.commit_id, status:'pass', metrics:{worst_ir_drop_mv:i+1}
        }))
      });
      AppStore.refresh();
      Router.navigate('analytics');
    }""",
        existing_diff,
    )
    page.click("#wbTrends-compare")
    with page.expect_request(base + DIFF):
        page.click("#btnWsaOpenReview")
    page.evaluate("testPanel.Router.refreshActive()")
    assert page.evaluate("testPanel.state.vcs.diffData") is None
    assert len(calls) == 1
    first = calls[0]
    assert (first["base_ref"], first["head_ref"]) == ("abc12345", "def67890")
    assert first["include_geometry"] and first["include_physics"]

    # Navigate to a different pair before the old HTTP reply arrives.
    page.evaluate("testPanel.Router.navigate('analytics')")
    page.click("#wbTrends-compare")
    page.click("#btnWsaSwap")
    page.click("#btnWsaOpenReview")
    with page.expect_response(
        lambda r: r.url == base + DIFF and r.request.post_data_json.get("base_ref") == "def67890"
    ):
        pending[0].fulfill(json={"summary": {"total_changes": 8}, "ecn_items": []})
    assert len(calls) == 2
    second = calls[1]
    assert (second["base_ref"], second["head_ref"]) == ("def67890", "abc12345")
    page.wait_for_function("!testPanel.state.vcs.diffBusy")
    page.evaluate("testPanel.Router.refreshActive()")
    assert "3 项变更" in page.inner_text("#edsWsSubtitle")
    assert len(calls) == 2
    with page.expect_response(base + DIFF):
        page.get_by_role("button", name="重新对比", exact=True).click()
    assert len(calls) == 3  # User-initiated refreshes still run.
