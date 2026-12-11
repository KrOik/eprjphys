"""Tests for jlc-extension/build_iframe.py (deterministic single-file iframe assembly)."""

from __future__ import annotations

import importlib.util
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


def test_committed_index_html_matches_assembled_sources() -> None:
    builder = _load_builder()
    assert builder.check() == [], "run `python jlc-extension/build_iframe.py` and commit index.html"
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
    with pytest.raises(builder.IframeBuildError, match="cycle"):
        builder.assemble(src)
    (src / "index.tpl.html").write_text("@@include ../x.html\n", encoding="utf-8")
    with pytest.raises(builder.IframeBuildError):
        builder.assemble(src)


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

