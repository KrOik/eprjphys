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
    textContent: '取消签核',
    getAttribute: () => 'ci_live_77',
    addEventListener(ev, fn) { if (ev === 'click') cancelClick = fn; },
  };
  const livePanel = {
    innerHTML: '',
    addEventListener() {},
    querySelector: (sel) => (sel === '#btnSoCancelCi' ? cancelBtn : null),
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
