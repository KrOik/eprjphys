"""Tests for stage-subset CI rerun with report merge and inline job cancellation."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from eprjphys.vcs import ci_runner
from eprjphys.vcs.manifest import WaiverEntry, default_manifest

ROOT = Path(__file__).resolve().parents[1]
BOARD = ROOT / "tests/fixtures/public/mini_2layer.epro2"
JS = ROOT / "jlc-extension/iframe/src/js"


def _node(script: str) -> None:
    executable = shutil.which("node")
    if not executable:
        pytest.skip("Node.js not installed")
    proc = subprocess.run(
        [executable, "-"],
        input=script,
        text=True,
        encoding="utf-8",
        cwd=JS,
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_partial_rerun_s4_executes_only_constraints_and_merges_base_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest = default_manifest(board_path=BOARD.name)
    manifest.gates.max_ir_drop_mv = 100.0
    manifest.gates.max_temp_rise_c = 50.0
    manifest.gates.max_impedance_violations = 99
    manifest.gates.enable_padcheck = False
    manifest.constraints.required_bom_fields = []
    manifest.targets["tapeout-signoff"].stages = [
        "integrity",
        "bom_netlist",
        "semantic_diff",
        "physics",
        "constraints",
        "native_drc",
    ]

    physics_calls = 0

    def fake_rails(*args: Any, **kwargs: Any) -> Any:
        nonlocal physics_calls
        physics_calls += 1
        rail = SimpleNamespace(net="VCC", max_drop_mv=5.0, peak_temp_rise_c=1.2)
        return SimpleNamespace(rails=[rail])

    def fake_impedance(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"violations_count": 0}

    monkeypatch.setattr(ci_runner, "scan_all_rails", fake_rails)
    monkeypatch.setattr(ci_runner, "run_impedance_scan", fake_impedance)

    # First run: full pipeline with a strict min trace width that causes S4 to fail.
    base_manifest = default_manifest(board_path=BOARD.name)
    base_manifest.gates = manifest.gates
    base_manifest.targets = manifest.targets
    base_manifest.constraints.required_bom_fields = []
    base_manifest.constraints.min_trace_width_mm.default = 99.0

    base_report = ci_runner.run_ci_pipeline(
        BOARD,
        manifest=base_manifest,
        target="tapeout-signoff",
        now_date="2026-06-01",
    )
    assert physics_calls == 1
    assert base_report["status"] == "fail"
    s4_base = next(s for s in base_report["stages"] if s["name"] == "constraints")
    assert s4_base["status"] == "fail"

    # Second run: relax S4 rule and re-run only constraints against base_report.
    fixed_manifest = default_manifest(board_path=BOARD.name)
    fixed_manifest.gates = manifest.gates
    fixed_manifest.targets = manifest.targets
    fixed_manifest.constraints.required_bom_fields = []
    fixed_manifest.constraints.min_trace_width_mm.default = 0.05

    frames: list[dict[str, Any]] = []
    merged = ci_runner.run_ci_pipeline(
        BOARD,
        manifest=fixed_manifest,
        target="tapeout-signoff",
        now_date="2026-06-01",
        stages=["constraints"],
        base_report=base_report,
        base_job_id="ci_base_1",
        on_progress=frames.append,
    )

    # S3 physics must NOT have re-run.
    assert physics_calls == 1
    assert merged["partial_rerun"] == {"stages": ["constraints"], "base_job_id": "ci_base_1"}
    assert [s["name"] for s in merged["stages"]] == [s["name"] for s in base_report["stages"]]
    for name in ("integrity", "bom_netlist", "semantic_diff", "physics", "native_drc"):
        assert next(s for s in merged["stages"] if s["name"] == name) == next(
            s for s in base_report["stages"] if s["name"] == name
        )
    s4_new = next(s for s in merged["stages"] if s["name"] == "constraints")
    assert s4_new["status"] == "pass"
    assert merged["status"] in ("pass", "warn")
    assert merged["metrics"]["worst_ir_drop_mv"] == base_report["metrics"]["worst_ir_drop_mv"]
    assert merged["source_integrity_verified"] is True
    assert frames[0]["total_stages"] == 1


def test_partial_rerun_re_evaluates_waivers_on_unchanged_stages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest = default_manifest(board_path=BOARD.name)
    manifest.gates.max_ir_drop_mv = 10.0
    manifest.gates.enable_padcheck = False
    manifest.targets["tapeout-signoff"].stages = ["integrity", "physics", "constraints"]

    physics_calls = 0

    def fake_rails(*args: Any, **kwargs: Any) -> Any:
        nonlocal physics_calls
        physics_calls += 1
        rail = SimpleNamespace(net="VCC", max_drop_mv=25.0, peak_temp_rise_c=1.0)
        return SimpleNamespace(rails=[rail])

    monkeypatch.setattr(ci_runner, "scan_all_rails", fake_rails)
    monkeypatch.setattr(ci_runner, "run_impedance_scan", lambda *a, **kw: {"violations_count": 0})

    base_report = ci_runner.run_ci_pipeline(
        BOARD, manifest=manifest, target="tapeout-signoff", now_date="2026-06-01"
    )
    assert physics_calls == 1
    assert base_report["status"] == "fail"
    assert base_report["signoff"]["level"] == "fail"

    # Add waiver for S3 IR drop finding and re-run only S4 constraints.
    manifest.waivers = [
        WaiverEntry("GATE_MAX_IR_DROP_MV", scope="*", reason="Approved", approved_by="qa")
    ]
    merged = ci_runner.run_ci_pipeline(
        BOARD,
        manifest=manifest,
        target="tapeout-signoff",
        now_date="2026-06-01",
        stages=["S4:constraints"],
        base_report=base_report,
    )
    assert physics_calls == 1
    assert merged["status"] in ("pass", "warn")
    assert merged["signoff"]["level"] == "waived"
    assert any(f["rule_id"] == "GATE_MAX_IR_DROP_MV" for f in merged["waived_findings"])


def test_partial_rerun_downgrades_on_sha_or_target_mismatch_and_rejects_when_full_signoff_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest = default_manifest(board_path=BOARD.name)
    manifest.gates.enable_padcheck = False
    manifest.targets["pr-fast"].stages = ["integrity", "physics", "constraints"]
    manifest.targets["tapeout-signoff"].stages = ["integrity", "physics", "constraints"]

    physics_calls = 0

    def fake_rails(*args: Any, **kwargs: Any) -> Any:
        nonlocal physics_calls
        physics_calls += 1
        rail = SimpleNamespace(net="VCC", max_drop_mv=2.0, peak_temp_rise_c=0.5)
        return SimpleNamespace(rails=[rail])

    monkeypatch.setattr(ci_runner, "scan_all_rails", fake_rails)
    monkeypatch.setattr(ci_runner, "run_impedance_scan", lambda *a, **kw: {"violations_count": 0})

    base_report = ci_runner.run_ci_pipeline(BOARD, manifest=manifest, target="pr-fast")
    assert physics_calls == 1

    # SHA mismatch -> downgrades to full run when require_full_signoff=False.
    tampered_base = dict(base_report, source_sha256="0" * 64)
    full_after_sha = ci_runner.run_ci_pipeline(
        BOARD,
        manifest=manifest,
        target="pr-fast",
        stages=["constraints"],
        base_report=tampered_base,
    )
    assert physics_calls == 2
    assert "partial_rerun" not in full_after_sha

    # Target mismatch -> downgrades to full run when require_full_signoff=False.
    full_after_target = ci_runner.run_ci_pipeline(
        BOARD,
        manifest=manifest,
        target="tapeout-signoff",
        stages=["constraints"],
        base_report=base_report,
    )
    assert physics_calls == 3
    assert "partial_rerun" not in full_after_target

    # require_full_signoff=True without matching base -> rejected (exit_code=2).
    rejected = ci_runner.run_ci_pipeline(
        BOARD,
        manifest=manifest,
        target="pr-fast",
        stages=["constraints"],
        base_report=tampered_base,
        require_full_signoff=True,
    )
    assert rejected["status"] == "error"
    assert rejected["exit_code"] == 2
    assert physics_calls == 3


def test_partial_rerun_verifies_post_run_sha256(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    board = tmp_path / BOARD.name
    board.write_bytes(BOARD.read_bytes())
    manifest = default_manifest(board_path=board.name)
    manifest.gates.enable_padcheck = False
    manifest.targets["pr-fast"].stages = ["integrity", "constraints"]

    base_report = ci_runner.run_ci_pipeline(board, manifest=manifest, target="pr-fast")
    assert base_report["source_integrity_verified"] is True

    orig_constraints = ci_runner._STAGE_RUNNERS["constraints"]

    def mutating_constraints(ctx: Any, stage: Any) -> None:
        orig_constraints(ctx, stage)
        board.write_bytes(board.read_bytes() + b"\n")

    monkeypatch.setitem(ci_runner._STAGE_RUNNERS, "constraints", mutating_constraints)
    mutated_report = ci_runner.run_ci_pipeline(
        board,
        manifest=manifest,
        target="pr-fast",
        stages=["constraints"],
        base_report=base_report,
    )
    assert mutated_report["source_integrity_verified"] is False
    assert mutated_report["status"] == "error"
    assert mutated_report["exit_code"] == 2
    assert any(f["rule_id"] == "INTEGRITY_SOURCE_MUTATED" for f in mutated_report["findings"])


def test_cancel_event_aborts_before_next_stage(monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = default_manifest(board_path=BOARD.name)
    manifest.targets["pr-fast"].stages = ["integrity", "bom_netlist", "constraints"]
    cancel_ev = threading.Event()
    ran: list[str] = []

    orig_integrity = ci_runner._STAGE_RUNNERS["integrity"]

    def integrity_then_cancel(ctx: Any, stage: Any) -> None:
        ran.append("integrity")
        orig_integrity(ctx, stage)
        cancel_ev.set()

    def should_not_run(ctx: Any, stage: Any) -> None:
        ran.append(stage.name)

    monkeypatch.setitem(ci_runner._STAGE_RUNNERS, "integrity", integrity_then_cancel)
    monkeypatch.setitem(ci_runner._STAGE_RUNNERS, "bom_netlist", should_not_run)
    monkeypatch.setitem(ci_runner._STAGE_RUNNERS, "constraints", should_not_run)

    from eprjphys.solvers.worker_runner import SolverWorkerError

    with pytest.raises(SolverWorkerError) as exc_info:
        ci_runner.run_ci_pipeline(
            BOARD, manifest=manifest, target="pr-fast", cancel_event=cancel_ev
        )
    assert exc_info.value.error_code == "CANCELLED"
    assert ran == ["integrity"]


@pytest.mark.integration
def test_http_bridge_partial_rerun_board_edit_downgrade_and_inline_cancel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from eprjphys.core.telemetry import reset_default_tracker
    from eprjphys.server.http_bridge import create_bridge_server

    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()

    physics_calls = 0
    entered = threading.Event()
    resume = threading.Event()
    pause_physics = False

    def fake_rails(*args: Any, **kwargs: Any) -> Any:
        nonlocal physics_calls
        physics_calls += 1
        if pause_physics:
            entered.set()
            resume.wait(5)
        return SimpleNamespace(
            rails=[SimpleNamespace(net="VCC", max_drop_mv=4.0, peak_temp_rise_c=1.0)]
        )

    monkeypatch.setattr(ci_runner, "scan_all_rails", fake_rails)
    monkeypatch.setattr(ci_runner, "run_impedance_scan", lambda *a, **kw: {"violations_count": 0})

    board = tmp_path / BOARD.name
    board.write_bytes(BOARD.read_bytes())
    server = create_bridge_server(
        port=0, host="127.0.0.1", quiet=True, cache_dir=tmp_path / "cache"
    )
    root_url = f"http://127.0.0.1:{server.server_port}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        req = urllib.request.Request(
            root_url + path,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={"Content-Type": "application/json"},
        )
        with opener.open(req, timeout=15) as resp:
            return json.load(resp)

    def wait_job(job_id: str) -> dict[str, Any]:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            res = request(f"/api/v1/ci/progress?job_id={job_id}")
            if res["status"] != "running":
                return res
            time.sleep(0.05)
        raise AssertionError(f"Job {job_id} timed out")

    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    try:
        # 1. Full async run
        init1 = request(
            "/api/v1/ci/run",
            {"board_path": str(board), "target": "tapeout-signoff", "async_job": True},
        )
        done1 = wait_job(init1["job_id"])
        assert done1["status"] == "done"
        assert physics_calls == 1

        # 2. Partial rerun of S4 constraints with matching base_job_id -> skips physics
        init2 = request(
            "/api/v1/ci/run",
            {
                "board_path": str(board),
                "target": "tapeout-signoff",
                "async_job": True,
                "stages": ["constraints"],
                "base_job_id": init1["job_id"],
            },
        )
        done2 = wait_job(init2["job_id"])
        assert done2["status"] == "done"
        assert physics_calls == 1
        assert done2["report"]["partial_rerun"] == {
            "stages": ["constraints"],
            "base_job_id": init1["job_id"],
        }

        # 3. Modify board -> require_full_signoff=True rejects partial rerun with HTTP 400
        board.write_bytes(board.read_bytes() + b" ")
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            request(
                "/api/v1/ci/run",
                {
                    "board_path": str(board),
                    "target": "tapeout-signoff",
                    "async_job": True,
                    "stages": ["constraints"],
                    "base_job_id": init1["job_id"],
                    "require_full_signoff": True,
                },
            )
        assert exc_info.value.code == 400

        # 4. Modified board with require_full_signoff=False downgrades to full run
        init3 = request(
            "/api/v1/ci/run",
            {
                "board_path": str(board),
                "target": "tapeout-signoff",
                "async_job": True,
                "stages": ["constraints"],
                "base_job_id": init1["job_id"],
            },
        )
        done3 = wait_job(init3["job_id"])
        assert done3["status"] == "done"
        assert physics_calls == 2
        assert "partial_rerun" not in done3["report"]

        # 5. Inline cancel via /api/v1/jobs/cancel signals cancel_event and sets status=cancelled
        pause_physics = True
        init4 = request(
            "/api/v1/ci/run",
            {"board_path": str(board), "target": "tapeout-signoff", "async_job": True},
        )
        assert entered.wait(10)
        cancel_resp = request("/api/v1/jobs/cancel", {"job_id": init4["job_id"]})
        assert cancel_resp["ok"] is True
        resume.set()
        done4 = wait_job(init4["job_id"])
        assert done4["status"] == "cancelled"
        assert done4["error"] is None
    finally:
        resume.set()
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        reset_default_tracker()


@pytest.mark.node
def test_frontend_stage_rerun_epconfigbus_s6_and_inline_cancel() -> None:
    _node(
        r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');

// 1. Test vcs_client.js: partial rerun body + cancelled status handling + previous report preserved
{
  const banners = [], errors = [], requests = [];
  const prevReport = { status: 'pass', target: 'tapeout-signoff', stages: [] };
  const state = {
    boardDirty: false,
    vcs: {
      boardPath: 'sample.epro2',
      ciTarget: 'tapeout-signoff',
      ciReport: prevReport,
      ciLastJobId: 'ci_prev_1',
    },
  };
  let pollMode = 'done';
  const env = {
    selectedCheckStages: () => ['integrity', 'physics', 'constraints', 'native_drc'],
    state,
    window: {},
    hasEda: () => false,
    showBanner(msg, lvl) { banners.push({ msg, lvl }); },
    showErrorBanner(e) { errors.push(e.message); },
    checkTargetLabel: () => '投板终审',
    PerformanceGuard: {
      confirmBeforeSolve: async () => ({ allowed: true }),
      beginPerfTask: () => () => {},
      applyPayload: (b) => b,
      mergeRequestOptions: (o) => o,
    },
    AppStore: { refresh() {} },
    Router: { updateBadges() {}, updateToolbar() {} },
    Bus: { emit() {} },
    setInterval() { return 1; },
    clearInterval() {},
    setTimeout(fn) { fn(); },
    async bridgeRequest(url, method, body) {
      requests.push({ url, method, body });
      if (url === '/api/v1/ci/run') {
        return {
          job_id: 'ci_next_2',
          status: 'running',
          progress: { state: 'running', percent: 0 },
        };
      }
      if (url.startsWith('/api/v1/ci/progress')) {
        if (pollMode === 'cancelled') {
          return { status: 'cancelled', progress: { state: 'cancelled' } };
        }
        return {
          job_id: 'ci_next_2',
          status: 'done',
          report: {
            status: 'pass',
            target: 'tapeout-signoff',
            stages: [{ name: 'constraints', status: 'pass' }],
          },
          progress: { state: 'done', percent: 100 },
        };
      }
      return { ok: true };
    },
  };
  vm.runInNewContext(fs.readFileSync('vcs_client.js', 'utf8'), env);
  (async () => {
    // Partial rerun forwards stages and base_job_id
    const res = await env.vcsRunCiPipeline({
      target: 'tapeout-signoff',
      stages: ['constraints'],
      baseJobId: 'ci_prev_1',
    });
    assert.ok(res && res.report);
    const runReq = requests.find((r) => r.url === '/api/v1/ci/run');
    assert.deepEqual(JSON.parse(JSON.stringify(runReq.body.stages)), ['constraints']);
    assert.equal(runReq.body.base_job_id, 'ci_prev_1');
    assert.equal(state.vcs.ciLastJobId, 'ci_next_2');

    // Cancelled poll stops cleanly without error banner and keeps previous report
    const savedReport = state.vcs.ciReport;
    pollMode = 'cancelled';
    const cancelledRes = await env.vcsRunCiPipeline({ target: 'tapeout-signoff' });
    assert.equal(cancelledRes, null);
    assert.deepEqual(errors, []);
    assert.equal(state.vcs.ciReport, savedReport);
    assert.equal(state.vcs.ciBusy, false);
    assert.equal(state.vcs.ciJobId, null);
    assert.equal(state.vcs.ciProgress, null);
    assert.ok(banners.some((b) => b.msg.includes('取消')));

    // vcsCancelCiPipeline posts to /api/v1/jobs/cancel
    state.vcs.ciJobId = 'ci_active_9';
    const ok = await env.vcsCancelCiPipeline();
    assert.equal(ok, true);
    const cancelReq = requests.find((r) => r.url === '/api/v1/jobs/cancel');
    assert.deepEqual(
      JSON.parse(JSON.stringify(cancelReq.body)),
      { id: 'ci_active_9', job_id: 'ci_active_9' },
    );
  })().catch((e) => { console.error(e); process.exitCode = 1; });
}

// 2. Test ws_signoff.js + ws_signoff_s6.js: S0-S6 rerun, EpConfigBus, inline cancel
{
  const plain = (v) => JSON.parse(JSON.stringify(v));
  let ws = null;
  let configHandler = null;
  const ciCalls = [];
  const cancelCalls = [];
  const state = {
    boardToken: 'tok1',
    boardDirty: false,
    vcs: {
      ciTarget: 'tapeout-signoff',
      ciBusy: false,
      ciJobId: null,
      ciLastJobId: 'ci_base_42',
      ciReport: {
        status: 'fail',
        target: 'tapeout-signoff',
        stages: [
          { id: 'S0:integrity', name: 'integrity', status: 'pass', executed: true },
          { id: 'S1:bom_netlist', name: 'bom_netlist', status: 'pass', executed: true },
          { id: 'S2:semantic_diff', name: 'semantic_diff', status: 'pass', executed: true },
          { id: 'S3:physics', name: 'physics', status: 'pass', executed: true },
          { id: 'S4:constraints', name: 'constraints', status: 'fail', executed: true },
          { id: 'S5:native_drc', name: 'native_drc', status: 'pass', executed: true },
          { id: 'S6:netcheck', name: 'netcheck', status: 'skipped', executed: false },
        ],
        findings: [],
        waived_findings: [],
        metrics: {},
      },
    },
  };
  const sandbox = {
    state,
    window: {},
    hasEda: () => false,
    selectedCheckStages: () => [
      'integrity', 'bom_netlist', 'semantic_diff',
      'physics', 'constraints', 'native_drc', 'netcheck',
    ],
    checkTargetLabel: () => '投板终审',
    escapeHtml: String,
    edsNum: (v) => v ?? null,
    vcsRunCiPipeline(opts) { ciCalls.push(opts); return Promise.resolve(null); },
    vcsCancelCiPipeline() { cancelCalls.push(state.vcs.ciJobId); return Promise.resolve(true); },
    EpConfigBus: {
      registerHandler(id, domains, fn) {
        if (id === 'signoff') configHandler = fn;
      },
    },
    AppStore: {
      selection: null,
      select(s) { this.selection = s; },
      getRuleSpec() {},
      getMetricSpec() {},
    },
    Bus: { on() {}, emit() {} },
    Router: {
      register(id, mod) { if (id === 'signoff') ws = mod; },
      refreshActive() {},
      updateToolbar() {},
      updateBadges() {},
      current: () => 'signoff',
    },
    document: { addEventListener() {}, getElementById: () => null },
    EDS: {
      StageCard: (d) => '<div class="eds-stage-card">' + d.stage_id + '</div>',
      VerdictBadge: (l) => l,
      MetricAtom: (d) => d.metricKey + '=' + d.value,
      InspectorSection: (t, b) => t + b,
      TechDetails: () => '',
      EmptyState: (o) => o.title,
    },
  };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync('ws_signoff_s6.js', 'utf8'), sandbox);
  vm.runInContext(fs.readFileSync('ws_signoff.js', 'utf8'), sandbox);

  // Every stage S0-S6 renders a single-stage rerun button
  const ctx = { board: {}, revision: {} };
  for (const st of state.vcs.ciReport.stages) {
    const html = ws.renderInspector({ ws: 'signoff', kind: 'stage', id: st.id, item: st }, ctx);
    assert.match(html, new RegExp('data-so-rerun-stage="' + st.name + '"'));
  }

  // Clicking S4 single-stage rerun button calls vcsRunCiPipeline with constraints + baseJobId
  let s4Click = null;
  const fakeBody = {
    firstElementChild: { dataset: {} },
    querySelector(sel) {
      if (sel === '[data-so-rerun-stage]') {
        return {
          getAttribute: () => 'constraints',
          addEventListener(ev, fn) { if (ev === 'click') s4Click = fn; },
        };
      }
      return null;
    },
    querySelectorAll: () => [],
  };
  const s4Sel = {
    ws: 'signoff',
    kind: 'stage',
    id: 'S4:constraints',
    item: state.vcs.ciReport.stages[4],
  };
  ws.bindInspector(fakeBody, s4Sel);
  s4Click();
  assert.deepEqual(plain(ciCalls.pop()), {
    target: 'tapeout-signoff',
    stages: ['constraints'],
    baseJobId: 'ci_base_42',
    triggerSource: 'manual',
  });

  // EpConfigBus maps design_rules & layout_limits -> constraints, power_intent -> physics
  configHandler({ domains: ['design_rules'] });
  assert.deepEqual(
    plain(ciCalls.pop()),
    { target: 'tapeout-signoff', stages: ['constraints'], baseJobId: 'ci_base_42' },
  );
  configHandler({ domains: ['layout_limits'] });
  assert.deepEqual(
    plain(ciCalls.pop()),
    { target: 'tapeout-signoff', stages: ['constraints'], baseJobId: 'ci_base_42' },
  );
  configHandler({ domains: ['power_intent'] });
  assert.deepEqual(
    plain(ciCalls.pop()),
    { target: 'tapeout-signoff', stages: ['physics'], baseJobId: 'ci_base_42' },
  );
  configHandler({ domains: ['manifest'] });
  assert.deepEqual(plain(ciCalls.pop()), { target: 'tapeout-signoff' });

  // rerunS6WithSchematicRefresh passes netcheck + baseJobId
  const s6Mod = vm.runInContext('WsSignoffS6', sandbox);
  s6Mod.rerunS6WithSchematicRefresh(state.vcs.ciReport, {
    state,
    hasEda: () => false,
    vcsRunCiPipeline: sandbox.vcsRunCiPipeline,
  });
  assert.deepEqual(plain(ciCalls.pop()), {
    target: 'tapeout-signoff',
    triggerSource: 'manual',
    forceSchematicRefresh: true,
    stages: ['netcheck'],
    baseJobId: 'ci_base_42',
  });

  // Live progress banner includes inline Cancel button bound to ciJobId
  state.vcs.ciBusy = true;
  state.vcs.ciJobId = 'ci_live_77';
  state.vcs.ciProgress = {
    state: 'running',
    current_stage_id: 'S3:physics',
    completed_stages: 1,
    total_stages: 6,
    percent: 30,
    elapsed_ms: 2000,
    eta_ms: 4000,
    partial_stages: [],
  };
  let cancelClick = null;
  const cancelBtn = {
    disabled: false,
    dataset: {},
    textContent: '取消签核',
    getAttribute: () => 'ci_live_77',
    addEventListener(ev, fn) { if (ev === 'click') cancelClick = fn; },
  };
  const livePanel = {
    innerHTML: '',
    addEventListener() {},
    querySelector: (sel) => (sel.includes('#btnSoCancelCi') ? cancelBtn : null),
    querySelectorAll: () => [],
  };
  ws.render(livePanel, ctx);
  assert.match(livePanel.innerHTML, /id="btnSoCancelCi"/);
  assert.match(livePanel.innerHTML, /data-so-cancel-ci="ci_live_77"/);
  cancelClick();
  assert.deepEqual(cancelCalls, ['ci_live_77']);
  assert.equal(cancelBtn.disabled, true);
}
"""
    )


def test_cancelled_report_rejected_as_partial_baseline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest = default_manifest(board_path=BOARD.name)
    manifest.gates.enable_padcheck = False
    manifest.constraints.required_bom_fields = []
    manifest.constraints.min_trace_width_mm.default = 99.0
    manifest.targets["tapeout-signoff"].stages = [
        "integrity",
        "physics",
        "constraints",
        "native_drc",
    ]

    physics_calls = 0

    def fake_rails(*args: Any, **kwargs: Any) -> Any:
        nonlocal physics_calls
        physics_calls += 1
        return SimpleNamespace(
            rails=[SimpleNamespace(net="VCC", max_drop_mv=3.0, peak_temp_rise_c=0.8)]
        )

    monkeypatch.setattr(ci_runner, "scan_all_rails", fake_rails)
    monkeypatch.setattr(ci_runner, "run_impedance_scan", lambda *a, **kw: {"violations_count": 0})

    full_report = ci_runner.run_ci_pipeline(
        BOARD,
        manifest=manifest,
        target="tapeout-signoff",
        now_date="2026-06-01",
    )
    assert full_report["status"] == "fail"
    assert full_report["exit_code"] == 1
    assert physics_calls == 1

    cancelled = ci_runner._cancelled_report(
        board_path=BOARD,
        target="tapeout-signoff",
        project_name=manifest.project.name,
        source_sha256=full_report["source_sha256"],
        stage_records=full_report["stages"][:3],
        metrics=full_report["metrics"],
        duration_ms=12.5,
    )
    assert cancelled["source_integrity_verified"] is False
    assert cancelled["cancelled"] is True

    run_stages, verified_base, is_partial, downgraded = ci_runner._resolve_partial_plan(
        requested_stages=["native_drc"],
        target_stages=manifest.targets["tapeout-signoff"].stages,
        base_report=cancelled,
        source_sha256=full_report["source_sha256"],
        target="tapeout-signoff",
    )
    assert is_partial is False
    assert downgraded is True
    assert verified_base is None
    assert run_stages == manifest.targets["tapeout-signoff"].stages

    # Normal mode downgrades to full run and preserves real constraint failures (never false pass).
    downgraded_report = ci_runner.run_ci_pipeline(
        BOARD,
        manifest=manifest,
        target="tapeout-signoff",
        now_date="2026-06-01",
        stages=["native_drc"],
        base_report=cancelled,
        require_full_signoff=False,
    )
    assert physics_calls == 2
    assert "partial_rerun" not in downgraded_report
    assert downgraded_report["status"] == "fail"
    assert downgraded_report["exit_code"] == 1
    assert downgraded_report["signoff"]["level"] == "fail"

    # Strict signoff mode blocks with config error exit_code=2.
    blocked_report = ci_runner.run_ci_pipeline(
        BOARD,
        manifest=manifest,
        target="tapeout-signoff",
        now_date="2026-06-01",
        stages=["native_drc"],
        base_report=cancelled,
        require_full_signoff=True,
    )
    assert physics_calls == 2
    assert blocked_report["status"] == "error"
    assert blocked_report["exit_code"] == 2
    assert any("cancelled" in f["message"].lower() for f in blocked_report["findings"])


def test_partial_rerun_rejects_cross_pcb_index_and_incomplete_structure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest = default_manifest(board_path=BOARD.name)
    manifest.gates.enable_padcheck = False
    manifest.targets["pr-fast"].stages = ["integrity", "physics", "constraints"]

    physics_calls = 0

    def fake_rails(*args: Any, **kwargs: Any) -> Any:
        nonlocal physics_calls
        physics_calls += 1
        return SimpleNamespace(
            rails=[SimpleNamespace(net="VCC", max_drop_mv=2.0, peak_temp_rise_c=0.5)]
        )

    orig_load_board = ci_runner.load_board

    def fake_load_board(path: Any, *, pcb_index: int | None = None) -> Any:
        return orig_load_board(path)

    monkeypatch.setattr(ci_runner, "load_board", fake_load_board)
    monkeypatch.setattr(ci_runner, "scan_all_rails", fake_rails)
    monkeypatch.setattr(ci_runner, "run_impedance_scan", lambda *a, **kw: {"violations_count": 0})

    base_pcb0 = ci_runner.run_ci_pipeline(
        BOARD,
        pcb_index=0,
        manifest=manifest,
        target="pr-fast",
        now_date="2026-06-01",
    )
    assert base_pcb0["pcb_index"] == 0
    assert physics_calls == 1

    # Direct _resolve_partial_plan rejects pcb_index=1 and pcb_index=None against pcb_index=0 base.
    for other_idx in (1, None):
        _, verified_base, is_partial, downgraded = ci_runner._resolve_partial_plan(
            requested_stages=["constraints"],
            target_stages=manifest.targets["pr-fast"].stages,
            base_report=base_pcb0,
            source_sha256=base_pcb0["source_sha256"],
            target="pr-fast",
            pcb_index=other_idx,
        )
        assert is_partial is False
        assert downgraded is True
        assert verified_base is None

    # Pipeline with require_full_signoff=True returns exit_code=2 citing pcb_index.
    blocked = ci_runner.run_ci_pipeline(
        BOARD,
        pcb_index=1,
        manifest=manifest,
        target="pr-fast",
        now_date="2026-06-01",
        stages=["constraints"],
        base_report=base_pcb0,
        require_full_signoff=True,
    )
    assert blocked["status"] == "error"
    assert blocked["exit_code"] == 2
    assert any("pcb_index" in f["message"] for f in blocked["findings"])
    assert physics_calls == 1

    # Pipeline with require_full_signoff=False downgrades to full run for pcb_index=1.
    downgraded = ci_runner.run_ci_pipeline(
        BOARD,
        pcb_index=1,
        manifest=manifest,
        target="pr-fast",
        now_date="2026-06-01",
        stages=["constraints"],
        base_report=base_pcb0,
        require_full_signoff=False,
    )
    assert physics_calls == 2
    assert "partial_rerun" not in downgraded
    assert downgraded["pcb_index"] == 1

    # Matching pcb_index=0 succeeds as a partial rerun without re-running physics.
    matched = ci_runner.run_ci_pipeline(
        BOARD,
        pcb_index=0,
        manifest=manifest,
        target="pr-fast",
        now_date="2026-06-01",
        stages=["constraints"],
        base_report=base_pcb0,
        require_full_signoff=True,
    )
    assert physics_calls == 2
    assert matched["partial_rerun"]["stages"] == ["constraints"]

    # Incomplete structural fields (non-terminal status, missing findings/signoff) are rejected.
    for mutation in (
        {"status": "error"},
        {"findings": None},
        {"waived_findings": None},
        {"signoff": None},
        {"signoff": {}},
    ):
        corrupted = dict(base_pcb0, **mutation)
        ok, reason = ci_runner.validate_partial_base_report(
            corrupted,
            source_sha256=base_pcb0["source_sha256"],
            target="pr-fast",
            pcb_index=0,
        )
        assert ok is False
        assert reason


def test_partial_rerun_detects_non_rerun_condition_drift_and_missing_conditions_hash(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    manifest = default_manifest(board_path=BOARD.name)
    manifest.gates.max_ir_drop_mv = 100.0
    manifest.gates.enable_padcheck = False
    manifest.targets["tapeout-signoff"].stages = ["integrity", "physics", "constraints"]

    physics_calls = 0

    def fake_rails(*args: Any, **kwargs: Any) -> Any:
        nonlocal physics_calls
        physics_calls += 1
        return SimpleNamespace(
            rails=[SimpleNamespace(net="VCC", max_drop_mv=5.0, peak_temp_rise_c=1.0)]
        )

    monkeypatch.setattr(ci_runner, "scan_all_rails", fake_rails)
    monkeypatch.setattr(ci_runner, "run_impedance_scan", lambda *a, **kw: {"violations_count": 0})

    base_report = ci_runner.run_ci_pipeline(
        BOARD,
        manifest=manifest,
        target="tapeout-signoff",
        now_date="2026-06-01",
    )
    assert physics_calls == 1
    assert isinstance(base_report.get("conditions_hash"), str) and base_report["conditions_hash"]

    # 1. Tightening a physics gate while only requesting constraints -> rejected / downgraded.
    tighter_gate = default_manifest(board_path=BOARD.name)
    tighter_gate.gates.max_ir_drop_mv = 1.0
    tighter_gate.gates.enable_padcheck = False
    tighter_gate.targets["tapeout-signoff"].stages = ["integrity", "physics", "constraints"]

    blocked_gate = ci_runner.run_ci_pipeline(
        BOARD,
        manifest=tighter_gate,
        target="tapeout-signoff",
        now_date="2026-06-01",
        stages=["constraints"],
        base_report=base_report,
        require_full_signoff=True,
    )
    assert blocked_gate["status"] == "error"
    assert blocked_gate["exit_code"] == 2
    assert any("physics" in f["message"] for f in blocked_gate["findings"])
    assert physics_calls == 1

    downgraded_gate = ci_runner.run_ci_pipeline(
        BOARD,
        manifest=tighter_gate,
        target="tapeout-signoff",
        now_date="2026-06-01",
        stages=["constraints"],
        base_report=base_report,
        require_full_signoff=False,
    )
    assert physics_calls == 2
    assert "partial_rerun" not in downgraded_gate
    assert downgraded_gate["status"] == "fail"

    # 2. Changing solver condition dx_mm while only requesting constraints -> rejected.
    changed_dx = default_manifest(board_path=BOARD.name)
    changed_dx.gates.max_ir_drop_mv = 100.0
    changed_dx.gates.enable_padcheck = False
    changed_dx.targets["tapeout-signoff"].stages = ["integrity", "physics", "constraints"]
    changed_dx.targets["tapeout-signoff"].dx_mm = 0.25

    blocked_dx = ci_runner.run_ci_pipeline(
        BOARD,
        manifest=changed_dx,
        target="tapeout-signoff",
        now_date="2026-06-01",
        stages=["constraints"],
        base_report=base_report,
        require_full_signoff=True,
    )
    assert blocked_dx["status"] == "error"
    assert blocked_dx["exit_code"] == 2
    assert physics_calls == 2

    # 3. Changing intent_hash while only requesting constraints -> rejected.
    intent_file = tmp_path / "power-intent.yaml"
    intent_file.write_text("schema_version: 1\nrails: []\n", encoding="utf-8")
    changed_intent = default_manifest(board_path=BOARD.name)
    changed_intent.project.intent = str(intent_file)
    changed_intent.gates.max_ir_drop_mv = 100.0
    changed_intent.gates.enable_padcheck = False
    changed_intent.targets["tapeout-signoff"].stages = ["integrity", "physics", "constraints"]

    blocked_intent = ci_runner.run_ci_pipeline(
        BOARD,
        manifest=changed_intent,
        target="tapeout-signoff",
        now_date="2026-06-01",
        stages=["constraints"],
        base_report=base_report,
        require_full_signoff=True,
    )
    assert blocked_intent["status"] == "error"
    assert blocked_intent["exit_code"] == 2
    assert physics_calls == 2

    # 4. Legacy base report missing conditions_hash -> rejected under strict signoff.
    legacy_base = dict(base_report)
    legacy_base.pop("conditions_hash", None)
    blocked_legacy = ci_runner.run_ci_pipeline(
        BOARD,
        manifest=manifest,
        target="tapeout-signoff",
        now_date="2026-06-01",
        stages=["constraints"],
        base_report=legacy_base,
        require_full_signoff=True,
    )
    assert blocked_legacy["status"] == "error"
    assert blocked_legacy["exit_code"] == 2
    assert any("conditions_hash" in f["message"] for f in blocked_legacy["findings"])
    assert physics_calls == 2

    # 5. Modifying only constraints-scoped gate while rerunning constraints -> allowed.
    constraints_only = default_manifest(board_path=BOARD.name)
    constraints_only.gates.max_ir_drop_mv = 100.0
    constraints_only.gates.enable_padcheck = True
    constraints_only.targets["tapeout-signoff"].stages = ["integrity", "physics", "constraints"]

    allowed_constraints = ci_runner.run_ci_pipeline(
        BOARD,
        manifest=constraints_only,
        target="tapeout-signoff",
        now_date="2026-06-01",
        stages=["constraints"],
        base_report=base_report,
        require_full_signoff=False,
    )
    assert physics_calls == 2
    assert allowed_constraints["partial_rerun"]["stages"] == ["constraints"]


@pytest.mark.integration
def test_http_bridge_rejects_cross_pcb_index_and_condition_drift_partial_rerun(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from eprjphys.core.telemetry import reset_default_tracker
    from eprjphys.server.http_bridge import create_bridge_server

    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()

    physics_calls = 0

    def fake_rails(*args: Any, **kwargs: Any) -> Any:
        nonlocal physics_calls
        physics_calls += 1
        return SimpleNamespace(
            rails=[SimpleNamespace(net="VCC", max_drop_mv=4.0, peak_temp_rise_c=1.0)]
        )

    orig_load_board = ci_runner.load_board

    def fake_load_board(path: Any, *, pcb_index: int | None = None) -> Any:
        return orig_load_board(path)

    monkeypatch.setattr(ci_runner, "load_board", fake_load_board)
    monkeypatch.setattr(ci_runner, "scan_all_rails", fake_rails)
    monkeypatch.setattr(ci_runner, "run_impedance_scan", lambda *a, **kw: {"violations_count": 0})

    board = tmp_path / BOARD.name
    board.write_bytes(BOARD.read_bytes())
    server = create_bridge_server(
        port=0, host="127.0.0.1", quiet=True, cache_dir=tmp_path / "cache"
    )
    root_url = f"http://127.0.0.1:{server.server_port}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        req = urllib.request.Request(
            root_url + path,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={"Content-Type": "application/json"},
        )
        with opener.open(req, timeout=15) as resp:
            return json.load(resp)

    def wait_job(job_id: str) -> dict[str, Any]:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            res = request(f"/api/v1/ci/progress?job_id={job_id}")
            if res["status"] != "running":
                return res
            time.sleep(0.05)
        raise AssertionError(f"Job {job_id} timed out")

    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    try:
        # 1. Full async run on pcb_index=1
        init0 = request(
            "/api/v1/ci/run",
            {
                "board_path": str(board),
                "pcb_index": 1,
                "target": "tapeout-signoff",
                "async_job": True,
            },
        )
        done0 = wait_job(init0["job_id"])
        assert done0["status"] == "done"
        assert done0["report"]["pcb_index"] == 1
        assert physics_calls == 1

        # 2. Cross-pcb_index partial rerun (pcb_index=2) with require_full_signoff=True -> HTTP 400
        with pytest.raises(urllib.error.HTTPError) as exc_pcb:
            request(
                "/api/v1/ci/run",
                {
                    "board_path": str(board),
                    "pcb_index": 2,
                    "target": "tapeout-signoff",
                    "async_job": True,
                    "stages": ["constraints"],
                    "base_job_id": init0["job_id"],
                    "require_full_signoff": True,
                },
            )
        assert exc_pcb.value.code == 400
        err_body = json.loads(exc_pcb.value.read().decode("utf-8"))
        assert "pcb_index" in err_body["error"]["message"]

        # 3. Cross-pcb_index partial rerun with require_full_signoff=False -> downgrades to full run
        init1 = request(
            "/api/v1/ci/run",
            {
                "board_path": str(board),
                "pcb_index": 2,
                "target": "tapeout-signoff",
                "async_job": True,
                "stages": ["constraints"],
                "base_job_id": init0["job_id"],
            },
        )
        done1 = wait_job(init1["job_id"])
        assert done1["status"] == "done"
        assert physics_calls == 2
        assert "partial_rerun" not in done1["report"]

        # 4. Non-rerun condition drift (dx_mm affects physics, requesting constraints) -> HTTP 400
        with pytest.raises(urllib.error.HTTPError) as exc_cond:
            request(
                "/api/v1/ci/run",
                {
                    "board_path": str(board),
                    "pcb_index": 1,
                    "target": "tapeout-signoff",
                    "dx_mm": 0.25,
                    "async_job": True,
                    "stages": ["constraints"],
                    "base_job_id": init0["job_id"],
                    "require_full_signoff": True,
                },
            )
        assert exc_cond.value.code == 400
        cond_body = json.loads(exc_cond.value.read().decode("utf-8"))
        assert "physics" in cond_body["error"]["message"]
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        reset_default_tracker()


def test_review_stages_fail_closed_on_unexecuted_cancelled_error_and_missing_findings() -> None:
    from datetime import date

    from eprjphys.vcs.ci.context import CiDependencies, CiRunContext
    from eprjphys.vcs.ci.findings import _make_finding
    from eprjphys.vcs.ci.report import overall_verdict
    from eprjphys.vcs.ci.signoff import _build_signoff, review_stages

    manifest = default_manifest(board_path=BOARD.name)
    ctx = CiRunContext(
        deps=CiDependencies(
            load_board=ci_runner.load_board,
            scan_all_rails=ci_runner.scan_all_rails,
            run_impedance_scan=ci_runner.run_impedance_scan,
            run_board_diff=ci_runner.run_board_diff,
            inspect_lceda_cli=ci_runner.inspect_lceda_cli,
            lceda_cli_adapter=ci_runner.LcedaCliAdapter,
        ),
        board_path=BOARD,
        manifest=manifest,
        manifest_path=None,
        target_cfg=manifest.targets["tapeout-signoff"],
        source_sha256="a" * 64,
        rules={},
        layout_limits={},
        layout_stage="physics",
    )

    # 1. Stage with executed=False (not skipped) must never be overwritten to pass.
    unexecuted_records = [
        {
            "id": "S3:physics",
            "name": "physics",
            "status": "pass",
            "required": True,
            "executed": False,
            "finding_count": 0,
            "metrics": {},
            "note": "",
        }
    ]
    active, waived = review_stages(ctx, unexecuted_records, {}, [], today=date(2026, 6, 1))
    assert unexecuted_records[0]["status"] == "fail"
    assert "integrity_warning" in unexecuted_records[0]
    status, exit_code = overall_verdict(active, source_verified=True)
    signoff = _build_signoff(
        overall_status=status,
        stage_records=unexecuted_records,
        active_findings=active,
        waived_findings=waived,
    )
    assert exit_code != 0
    assert signoff["level"] != "full"

    # 2. Stages with status='cancelled' or 'error' must never be overwritten to pass.
    for bad_status in ("cancelled", "error"):
        bad_records = [
            {
                "id": "S4:constraints",
                "name": "constraints",
                "status": bad_status,
                "required": True,
                "executed": True,
                "finding_count": 0,
                "metrics": {},
                "note": "",
            }
        ]
        active, waived = review_stages(ctx, bad_records, {}, [], today=date(2026, 6, 1))
        assert bad_records[0]["status"] == bad_status
        status, exit_code = overall_verdict(active, source_verified=True)
        signoff = _build_signoff(
            overall_status=status,
            stage_records=bad_records,
            active_findings=active,
            waived_findings=waived,
        )
        assert exit_code != 0
        assert signoff["level"] != "full"

    # 3. Historical failed stage with empty active AND waived findings stays fail with integrity alert.
    missing_evidence_records = [
        {
            "id": "S4:constraints",
            "name": "constraints",
            "status": "fail",
            "required": True,
            "executed": True,
            "finding_count": 3,
            "metrics": {"constraint_violations": 3},
            "note": "",
        }
    ]
    active, waived = review_stages(ctx, missing_evidence_records, {}, [], today=date(2026, 6, 1))
    assert missing_evidence_records[0]["status"] == "fail"
    assert "integrity_warning" in missing_evidence_records[0]
    assert any(f["rule_id"] == "SIGNOFF_STAGE_INTEGRITY_ERROR" for f in active)
    status, exit_code = overall_verdict(active, source_verified=True)
    signoff = _build_signoff(
        overall_status=status,
        stage_records=missing_evidence_records,
        active_findings=active,
        waived_findings=waived,
    )
    assert status == "fail"
    assert exit_code == 1
    assert signoff["level"] == "fail"

    # 4. Historical failed stage WITH matching waived finding transitions cleanly to pass/waived.
    manifest.waivers = [
        WaiverEntry("CONSTRAINT_MIN_TRACE_WIDTH", scope="*", reason="Approved", approved_by="qa")
    ]
    waivable_records = [
        {
            "id": "S4:constraints",
            "name": "constraints",
            "status": "fail",
            "required": True,
            "executed": True,
            "finding_count": 1,
            "metrics": {"constraint_violations": 1},
            "note": "",
        }
    ]
    waivable_findings = [
        _make_finding(
            rule_id="CONSTRAINT_MIN_TRACE_WIDTH",
            severity="error",
            stage="S4:constraints",
            message="Trace too narrow",
        )
    ]
    active, waived = review_stages(
        ctx, waivable_records, {}, waivable_findings, today=date(2026, 6, 1)
    )
    assert waivable_records[0]["status"] == "pass"
    assert not active
    assert len(waived) == 1
    status, exit_code = overall_verdict(active, source_verified=True)
    signoff = _build_signoff(
        overall_status=status,
        stage_records=waivable_records,
        active_findings=active,
        waived_findings=waived,
    )
    assert exit_code == 0
    assert signoff["level"] == "waived"

