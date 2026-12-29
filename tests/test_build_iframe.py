"""Tests for jlc-extension/build_iframe.py (deterministic single-file iframe assembly)."""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
EXT_DIR = REPO_ROOT / "jlc-extension"
BUILD_IFRAME_PY = EXT_DIR / "build_iframe.py"


def _load_builder():
    spec = importlib.util.spec_from_file_location("build_iframe_under_test", BUILD_IFRAME_PY)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_generated_index_html_matches_assembled_sources() -> None:
    builder = _load_builder()
    assert builder.check() == [], "run `python jlc-extension/build_iframe.py`"
    partials = builder.list_partials()
    assert partials, "template must include partials"
    for rel in partials:
        assert (EXT_DIR / "iframe" / "src" / rel).is_file(), rel


def test_assembly_is_deterministic_and_eol_insensitive(tmp_path: Path) -> None:
    builder = _load_builder()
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


def test_include_cycle_and_escape_are_rejected(tmp_path: Path) -> None:
    builder = _load_builder()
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
    sys.path.insert(0, str(EXT_DIR))
    try:
        import build_eext  # type: ignore[import-not-found]
    finally:
        sys.path.remove(str(EXT_DIR))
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
    sys.path.insert(0, str(EXT_DIR))
    try:
        import build_eext  # type: ignore[import-not-found]
    finally:
        sys.path.remove(str(EXT_DIR))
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


def test_development_iframe_derives_version_from_manifest() -> None:
    page = _load_builder().assemble()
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

