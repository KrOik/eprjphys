"""Tests for jlc-extension/build_iframe.py (deterministic single-file iframe assembly)."""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from script_loader import load_script_module, temporary_sys_path

REPO_ROOT = Path(__file__).resolve().parents[1]
EXT_DIR = REPO_ROOT / "jlc-extension"
BUILD_IFRAME_PY = EXT_DIR / "build_iframe.py"


@pytest.fixture(scope="module")
def builder():
    with load_script_module(BUILD_IFRAME_PY, module_name="build_iframe_under_test") as mod:
        yield mod


def test_generated_index_html_matches_assembled_sources(builder) -> None:
    assert builder.check() == [], "run `python jlc-extension/build_iframe.py`"
    partials = builder.list_partials()
    assert partials, "template must include partials"
    for rel in partials:
        assert (EXT_DIR / "iframe" / "src" / rel).is_file(), rel


def test_assembly_is_deterministic_and_eol_insensitive(tmp_path: Path, builder) -> None:
    src = tmp_path / "src"
    (src / "css").mkdir(parents=True)
    (src / "index.tpl.html").write_bytes(b"<style>\r\n@@include css/a.css\r\n</style>\r\n")
    (src / "css" / "a.css").write_bytes(b".a { color: red; }\n")
    out = tmp_path / "index.html"
    assert builder.assemble(src) == "<style>\n.a { color: red; }\n</style>\n"
    assert builder.write(out, src) is True
    assert builder.write(out, src) is False
    assert builder.check(out, src) == []
    # CRLF checkout of the generated file is still "up to date".
    out.write_bytes(out.read_bytes().replace(b"\n", b"\r\n"))
    assert builder.check(out, src) == []
    (src / "css" / "a.css").write_text(".a { color: blue; }\n", encoding="utf-8")
    problems = builder.check(out, src)
    assert problems and "stale" in problems[0]


def test_include_cycle_and_escape_are_rejected(tmp_path: Path, builder) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "index.tpl.html").write_text("@@include a.html\n", encoding="utf-8")
    (src / "a.html").write_text("@@include index.tpl.html\n", encoding="utf-8")
    for operation in (builder.assemble, builder.list_partials):
        with pytest.raises(builder.IframeBuildError, match="cycle"):
            operation(src)
    (src / "index.tpl.html").write_text("@@include ../x.html\n", encoding="utf-8")
    for operation in (builder.assemble, builder.list_partials):
        with pytest.raises(builder.IframeBuildError):
            operation(src)


def test_build_eext_precheck_runs_iframe_check() -> None:
    with temporary_sys_path(EXT_DIR):
        import build_eext  # type: ignore[import-not-found]
    assert build_eext.run_iframe_build_check(EXT_DIR) > 0


def test_eds_shell_structure_and_tokens_contract() -> None:
    from eprjphys.report.design_tokens import EDS_TOKENS_CSS, extract_token_block

    html_text = (EXT_DIR / "iframe" / "index.html").read_text(encoding="utf-8")
    assert extract_token_block(html_text) == EDS_TOKENS_CSS

    for ws in ("physics", "review", "signoff", "versions", "analytics"):
        assert f'data-ws="{ws}"' in html_text
    assert 'data-rtab="vcs"' not in html_text
    assert 'id="edsContextBar"' in html_text
    assert 'id="edsInspector"' in html_text
    assert 'id="edsStatusBar"' in html_text
    assert 'id="kpiCardTmax"' in html_text
    assert 'id="kpiCardDeltaT"' in html_text
    assert "function MetricAtom(" in html_text
    assert "function VerdictBadge(" in html_text
    assert "function StageCard(" in html_text
    assert "function TrendChart(" in html_text
    assert "function ChangeChip(" in html_text
    assert "Router.navigate" in html_text

    task_js = (EXT_DIR / "task_module.js").read_text(encoding="utf-8")
    assert "getCurrentTheme" in task_js
    assert "hostTheme" in task_js

    # Zero-config auto-load & per-project workspace isolation contracts
    assert "async function readEdaProjectContext(" in html_text
    assert "async function autoLoadOpenPcbIfReady(" in html_text
    assert "function applyAutoWorkspaceFromInspect(" in html_text
    assert "async function restoreAutoWorkspace(" in html_text
    assert "eprjphys_vcs_override_" in html_text
    assert 'id="btnRestoreAutoWorkspace"' in html_text

    # Remote endpoint confirmation, optional remember persistence, per-origin Vault Key,
    # and telemetry loopback guard.
    assert html_text.count("function initBridgeUrl(") == 1
    assert html_text.count("function getValidatedBridgeBase(") == 1
    assert 'id="edsConfirmCheckbox"' in html_text
    assert 'id="edsConfirmCheckboxRow"' in html_text
    assert "BRIDGE_URL_REMEMBER_REMOTE_KEY" in html_text
    assert "function isLoopbackEndpointUrl(" in html_text
    assert "function classifyEngineEndpoint(" in html_text
    assert "async function confirmAndApplyBridgeUrl(" in html_text
    assert "async function getVaultKeyForOrigin(" in html_text
    assert "await VaultSecurity.getVaultKeyForOrigin(baseUrl)" in html_text
    assert (
        "if (typeof isLoopbackEndpointUrl === 'function' && !isLoopbackEndpointUrl(base))"
        in html_text
    )


def test_signed_archive_hashes_match_final_bytes(tmp_path: Path) -> None:
    import zipfile

    from eprjphys.server import release_trust as rt

    local_key = rt.resolve_local_private_key_path(repo_root=REPO_ROOT)
    if local_key is None:
        pytest.skip("No local release key")
    with temporary_sys_path(EXT_DIR):
        import build_eext  # type: ignore[import-not-found]
    out_eext = tmp_path / "signed_exact.eext"
    version = json.loads((EXT_DIR / "extension.json").read_text("utf-8"))["version"]
    stamp = f"{version}+test+202612151200"
    build_eext.build_eext(
        EXT_DIR,
        out_eext,
        build_stamp=stamp,
        private_key_path=local_key,
    )
    with zipfile.ZipFile(out_eext, "r") as zf:
        att = json.loads(zf.read(rt.ATTESTATION_FILENAME).decode("utf-8"))
        expected_map = {}
        for name in zf.namelist():
            if name == rt.ATTESTATION_FILENAME:
                continue
            expected_map[name] = rt.compute_bytes_sha256(zf.read(name))
        trust = rt.verify_attestation_document(
            att,
            expected_artifact_kind="jlc_extension",
            expected_artifacts=expected_map,
            base_version=version,
            build_stamp=stamp,
        )
        assert trust.verified is True, trust


def test_ui_ux_bugfix_regressions() -> None:
    html_text = (EXT_DIR / "iframe" / "index.html").read_text(encoding="utf-8")

    # BUG-04: Global opaque <dialog> + #pinoutPreviewDialog surface & ::backdrop;
    # no undefined surface tokens
    assert "#pinoutPreviewDialog::backdrop" in html_text
    assert "dialog::backdrop" in html_text
    assert "--bg-elevated" not in html_text
    assert "--bg-surface" not in html_text
    assert "--border-default" not in html_text

    # BUG-08: Pinout preview & export read project_digest.counts
    assert "function resolvePinoutMeta(" in html_text
    assert "counts.components" in html_text

    # BUG-10 & JSON-free UX: PI dialog tab field isolation + structured regulator/load tables
    assert "const tabFields = {" in html_text
    assert "data-intent-tables" in html_text
    assert "function renderStructuredIntentTables(" in html_text

    # BUG-05: Silkscreen custom image vector SVG + PNG export
    assert "function buildCustomCanvasVectorSvg(" in html_text

    # BUG-12: Top revision breadcrumb prioritizes active VCS branch
    assert "const vcsBr = (state.vcs && state.vcs.initialized" in html_text

    # BUG-14: GND frequency subtitle sync, and virtual via drill unit/placeholder
    assert "const start = freqs?.length && freqs[0] > 0 ? EDS.frequency(freqs[0]) : 'DC'" in html_text
    assert "2.5D R(f)+jωL+jωC · ' + start + '~' + EDS.frequency(fmaxMhz * 1e6)" in html_text
    assert "孔径(mm)" in html_text

    # BUG-03 & BUG-15: SI study preserves activeStudy on net change, shows technical_detail,
    # translates generic
    assert "let activeStudy = null;" in html_text
    assert "generic: '通用规范'" in html_text

    # BUG-17: Filter/ESD mode 2 merges impedance nets and rail role components
    assert "const impChecks = (typeof getImpedanceChecks === 'function'" in html_text


def test_development_iframe_derives_version_from_manifest(builder) -> None:
    page = builder.assemble()
    version = json.loads((EXT_DIR / "extension.json").read_text("utf-8"))["version"]
    assert "__EPRJPHYS_VERSION__" not in page
    assert f"const EXTENSION_BASE_VERSION = '{version}'" in page


def test_build_eext_check_only_is_read_only_on_stale_artifacts(tmp_path: Path) -> None:
    fixture_ext = tmp_path / "jlc-extension"
    shutil.copytree(
        EXT_DIR,
        fixture_ext,
        ignore=shutil.ignore_patterns("node_modules", "__pycache__"),
    )
    shutil.copytree(
        REPO_ROOT / "src" / "eprjphys" / "report",
        tmp_path / "src" / "eprjphys" / "report",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    (tmp_path / "src" / "eprjphys" / "vcs").mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        REPO_ROOT / "src" / "eprjphys" / "vcs" / "metric_catalog.py",
        tmp_path / "src" / "eprjphys" / "vcs" / "metric_catalog.py",
    )
    (tmp_path / "src" / "eprjphys" / "demo").mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        REPO_ROOT / "src" / "eprjphys" / "demo" / "demo_snapshot.json",
        tmp_path / "src" / "eprjphys" / "demo" / "demo_snapshot.json",
    )

    dist_js = fixture_ext / "dist" / "index.js"
    iframe_html = fixture_ext / "iframe" / "index.html"
    orig_dist = dist_js.read_bytes()
    orig_iframe = iframe_html.read_bytes()

    # Mutate both an iframe partial and host source so both generated outputs are stale.
    shell_css = fixture_ext / "iframe" / "src" / "css" / "shell.css"
    shell_css.write_text(
        shell_css.read_text(encoding="utf-8") + "\n/* stale-check-fixture */\n",
        encoding="utf-8",
    )
    host_src = fixture_ext / "src" / "index.js"
    host_src.write_text(
        host_src.read_text(encoding="utf-8") + "\n// stale-check-fixture\n",
        encoding="utf-8",
    )

    proc = subprocess.run(
        [sys.executable, str(fixture_ext / "build_eext.py"), "--check-only", "--precheck"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "stale" in proc.stderr.lower()
    assert dist_js.read_bytes() == orig_dist
    assert iframe_html.read_bytes() == orig_iframe

    # Normal prepare_extension(..., rebuild=True) still refreshes stale bundles.
    spec = importlib.util.spec_from_file_location(
        "_fixture_build_eext", fixture_ext / "build_eext.py"
    )
    assert spec is not None and spec.loader is not None
    be = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(be)
    assert be.prepare_extension(fixture_ext, rebuild=True) > 0
    assert dist_js.read_bytes() != orig_dist
    assert iframe_html.read_bytes() != orig_iframe


def test_embedded_metric_catalog_matches_python_and_rejects_stale_bundle(
    tmp_path: Path, builder
) -> None:
    import re

    from eprjphys.vcs.metric_catalog import CATALOG, METRIC_ALIASES, catalog_as_dict

    expected = catalog_as_dict()

    html_text = (EXT_DIR / "iframe" / "index.html").read_text(encoding="utf-8")
    assert "@@metric-catalog" not in html_text
    match = re.search(r"^\s*const BUILT_IN_METRIC_CATALOG = (\{.*?\});\s*$", html_text, re.M)
    assert match is not None, "BUILT_IN_METRIC_CATALOG must be embedded in iframe/index.html"
    embedded = json.loads(match.group(1))
    assert embedded == expected

    # Verify exact catalog coverage invariants
    assert len(embedded["metrics"]) == len(CATALOG) == 102
    assert len(embedded["aliases"]) == len(METRIC_ALIASES) == 8
    assert sum(1 for spec in embedded["metrics"].values() if spec["polarity"] != "neutral") == 76
    assert sum(1 for spec in embedded["metrics"].values() if spec["condition_sensitive"]) == 38

    # Verify build_iframe.check() rejects stale embedded catalogs
    src = tmp_path / "src"
    src.mkdir()
    (src / "index.tpl.html").write_text("<script>\n@@metric-catalog\n</script>\n", encoding="utf-8")
    out = tmp_path / "index.html"
    assert builder.write(out, src) is True
    assert builder.check(out, src) == []
    stale_text = out.read_text(encoding="utf-8").replace(
        '"schema_version":' + json.dumps(expected["schema_version"]),
        '"schema_version":"stale"',
        1,
    )
    assert stale_text != out.read_text(encoding="utf-8")
    out.write_text(stale_text, encoding="utf-8")
    problems = builder.check(out, src)
    assert problems and "stale" in problems[0]


@pytest.mark.node
def test_iframe_metric_catalog_runtime_parity_and_standalone_partials() -> None:
    import re
    import shutil
    import subprocess

    from eprjphys.vcs.metric_catalog import CATALOG, METRIC_ALIASES, catalog_as_dict

    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")

    html_text = (EXT_DIR / "iframe" / "index.html").read_text(encoding="utf-8")
    match = re.search(r"^\s*const BUILT_IN_METRIC_CATALOG = (\{.*?\});\s*$", html_text, re.M)
    assert match is not None
    embedded_decl = match.group(0)

    src_js = EXT_DIR / "iframe" / "src" / "js"
    # 1. Verify runtime parity before daemon sync using the embedded catalog from index.html
    probe = f"""
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const srcJs = {json.dumps(str(src_js))};

const sandbox = {{
  console,
  setTimeout: () => {{}},
  window: {{}},
  document: {{}},
  state: {{ vcs: {{}} }},
  escapeHtml: (s) => String(s ?? ''),
  Router: {{ register() {{}} }},
}};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(
  {json.dumps(embedded_decl)} + '\\nthis.__BUILT_IN_METRIC_CATALOG = BUILT_IN_METRIC_CATALOG;',
  sandbox
);
vm.runInContext(
  fs.readFileSync(path.join(srcJs, 'core_utils.js'), 'utf8'),
  sandbox
);
vm.runInContext(
  fs.readFileSync(path.join(srcJs, 'core_state.js'), 'utf8') +
  '\\nthis.__CHECK_METRIC_LABELS = CHECK_METRIC_LABELS;',
  sandbox
);
vm.runInContext(
  fs.readFileSync(path.join(srcJs, 'store.js'), 'utf8') +
  '\\nthis.__AppStore = AppStore;',
  sandbox
);
const analyticsSrc = fs.readFileSync(path.join(srcJs, 'ws_analytics.js'), 'utf8');
// Expose internal lookup helpers from WsAnalytics IIFE for direct verification
const patchedAnalytics = analyticsSrc.replace(
  'renderInspector(sel) {{',
  '__inspect: {{ canonicalKey, isConditionSensitive, getPolarityInfo, ' +
  'conditionSensitiveKeys: Array.from(CONDITION_SENSITIVE_METRICS) }},\\n' +
  'renderInspector(sel) {{'
);
vm.runInContext(patchedAnalytics + '\\nthis.__WsAnalytics = WsAnalytics;', sandbox);

const labels = sandbox.__CHECK_METRIC_LABELS;
const store = sandbox.__AppStore;
const inspect = sandbox.__WsAnalytics.__inspect;
const catalog = sandbox.__BUILT_IN_METRIC_CATALOG;

const specs = {{}};
const polarities = {{}};
const condSensitive = {{}};
for (const key of Object.keys(catalog.metrics)) {{
  specs[key] = store.getMetricSpec(key);
  polarities[key] = inspect.getPolarityInfo(key).polarity;
  condSensitive[key] = inspect.isConditionSensitive(key);
}}
const aliasResolved = {{}};
const aliasSpecs = {{}};
for (const alias of Object.keys(catalog.aliases)) {{
  aliasResolved[alias] = inspect.canonicalKey(alias);
  aliasSpecs[alias] = store.getMetricSpec(alias);
}}
const legacyIrDropSpec = store.getMetricSpec('ir_drop_mv');
const nonexistentCond = {{}};
for (const k of ['max_delta_t_c', 'max_ir_drop_mv', 'max_temp_c', 'pdn_target_violations']) {{
  nonexistentCond[k] = inspect.isConditionSensitive(k);
}}

// Verify runtime sync override still works via AppStore.setMetricCatalog
store.setMetricCatalog({{
  metrics: {{
    format_audit_errors: {{
      ...catalog.metrics.format_audit_errors,
      label_zh: '运行时覆盖',
    }},
  }},
  aliases: {{ custom_alias: 'worst_ir_drop_mv' }},
}});
const afterOverride = {{
  overriddenLabel: store.getMetricSpec('format_audit_errors').label_zh,
  preservedOther: store.getMetricSpec('worst_ir_drop_mv').label_zh,
  customAlias: inspect.canonicalKey('custom_alias'),
  legacyStillWorks: store.getMetricSpec('ir_drop_mv').key,
}};

console.log(JSON.stringify({{
  labels,
  specs,
  polarities,
  condSensitive,
  conditionSensitiveKeys: inspect.conditionSensitiveKeys,
  aliasResolved,
  aliasSpecs,
  legacyIrDropSpec,
  nonexistentCond,
  afterOverride,
}}));
"""
    proc = subprocess.run(
        [node, "-"], input=probe, capture_output=True, text=True, encoding="utf-8"
    )
    assert proc.returncode == 0, f"Node failed:\n{proc.stderr}"
    res = json.loads(proc.stdout.strip())

    py_catalog = catalog_as_dict()
    for key, spec in py_catalog["metrics"].items():
        canonical = METRIC_ALIASES.get(key, key)
        assert res["labels"].get(key) == spec["label_zh"], f"label mismatch for {key}"
        assert res["specs"][key] == py_catalog["metrics"][canonical], (
            f"AppStore.getMetricSpec mismatch for {key}"
        )
        assert res["polarities"][key] == spec["polarity"], f"polarity mismatch for {key}"
        assert res["condSensitive"][key] is spec["condition_sensitive"], f"cond mismatch for {key}"

    # All 17 UI-only labels preserved
    ui_only_keys = {
        "assertions_checked",
        "assertions_skipped",
        "collision_3d_errors",
        "collision_3d_warnings",
        "electrical_warnings",
        "electrical_erc_errors",
        "native_drc_warnings",
        "native_drc_waived_esd_open_links",
        "collision_3d_coverage_ratio",
        "dfm_unresolved_pad_records",
        "padcheck_unresolved_pad_records",
        "padcheck_skipped",
        "pads_checked",
        "default_base_rules_active",
        "format_audit_ok",
        "schematic_pins_count",
        "schematic_sheets_count",
    }
    assert len(ui_only_keys) == 17
    for k in ui_only_keys:
        assert k not in CATALOG
        assert k in res["labels"] and res["labels"][k]

    # All 8 aliases + legacy ir_drop_mv
    assert res["aliasResolved"] == METRIC_ALIASES
    for alias, target in METRIC_ALIASES.items():
        assert res["aliasSpecs"][alias]["key"] == target
    assert res["legacyIrDropSpec"]["key"] == "max_drop_mv"

    # Zero nonexistent keys in CONDITION_SENSITIVE_METRICS
    assert set(res["conditionSensitiveKeys"]) == {
        k for k, spec in CATALOG.items() if spec.condition_sensitive
    }
    assert all(v is False for v in res["nonexistentCond"].values())

    # Runtime override via setMetricCatalog works without losing built-in entries
    assert res["afterOverride"] == {
        "overriddenLabel": "运行时覆盖",
        "preservedOther": CATALOG["worst_ir_drop_mv"].label_zh,
        "customAlias": "worst_ir_drop_mv",
        "legacyStillWorks": "max_drop_mv",
    }

    # 2. Verify standalone raw partials evaluate without ReferenceError when catalog is absent
    standalone_probe = f"""
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const srcJs = {json.dumps(str(src_js))};
const sandbox = {{
  console,
  window: {{}},
  document: {{}},
  state: {{ vcs: {{}} }},
  escapeHtml: (s) => String(s ?? ''),
  Router: {{ register() {{}} }},
}};
sandbox.window = sandbox;
vm.createContext(sandbox);
for (const f of ['core_utils.js', 'core_state.js', 'store.js', 'ws_analytics.js']) {{
  vm.runInContext(fs.readFileSync(path.join(srcJs, f), 'utf8'), sandbox);
}}
console.log('ok');
"""
    proc2 = subprocess.run(
        [node, "-"], input=standalone_probe, capture_output=True, text=True, encoding="utf-8"
    )
    assert proc2.returncode == 0 and proc2.stdout.strip() == "ok", proc2.stderr


def test_host_and_task_module_assembly_matches_repo_and_detects_drift(tmp_path: Path, builder) -> None:
    assert builder.check_host() == [], "run `python jlc-extension/build_iframe.py`"
    assert builder.check_task_module() == [], "run `python jlc-extension/build_iframe.py`"

    # Deterministic task module assembly, EOL-insensitive check, and drift detection.
    src_root = tmp_path / "src"
    task_dir = src_root / "task"
    task_dir.mkdir(parents=True)
    (task_dir / "part_a.js").write_bytes(b"  const A = 1;\r\n")
    (task_dir / "index.js").write_bytes(
        b"var eprjphysTaskModule = (() => {\r\n  /* @@include task/part_a.js */\r\n  return { A };\r\n})();\r\n"
    )
    out_task = tmp_path / "task_module.js"
    assembled = builder.assemble_task_module(task_dir / "index.js")
    assert assembled == "var eprjphysTaskModule = (() => {\n  const A = 1;\n  return { A };\n})();\n"
    assert builder.write_task_module(out_task, task_dir / "index.js") is True
    assert builder.write_task_module(out_task, task_dir / "index.js") is False
    assert builder.check_task_module(out_task, task_dir / "index.js") == []

    # CRLF checkout is accepted, content drift is rejected.
    out_task.write_bytes(out_task.read_bytes().replace(b"\n", b"\r\n"))
    assert builder.check_task_module(out_task, task_dir / "index.js") == []
    (task_dir / "part_a.js").write_text("  const A = 2;\n", encoding="utf-8")
    problems = builder.check_task_module(out_task, task_dir / "index.js")
    assert problems and "stale" in problems[0]

    # Cycle and path escape rejection in JS includes.
    (task_dir / "part_a.js").write_text("/* @@include task/index.js */\n", encoding="utf-8")
    with pytest.raises(builder.IframeBuildError, match="cycle"):
        builder.assemble_task_module(task_dir / "index.js")
    (task_dir / "part_a.js").write_text("/* @@include ../outside.js */\n", encoding="utf-8")
    with pytest.raises(builder.IframeBuildError):
        builder.assemble_task_module(task_dir / "index.js")


def test_host_assembly_injects_board_load_worker_and_checks_markers(
    tmp_path: Path, builder
) -> None:
    assert builder.check_host() == [], "run `python jlc-extension/build_iframe.py`"
    dist_text = (EXT_DIR / "dist" / "index.js").read_text(encoding="utf-8")
    assert "/* @@bridge-protocol */" not in dist_text
    assert "/* @@board-load-worker */" not in dist_text
    assert "const BoardLoadWorker = (() => {" in dist_text
    assert "FALLBACK_SOURCE_CHUNK_CHARS" in dist_text

    # Verify missing /* @@board-load-worker */ marker raises IframeBuildError.
    bad_host = tmp_path / "index.js"
    bad_host.write_text("/* @@bridge-protocol */\n", encoding="utf-8")
    with pytest.raises(builder.IframeBuildError, match="board-load-worker"):
        builder.assemble_host(host_src_path=bad_host)


