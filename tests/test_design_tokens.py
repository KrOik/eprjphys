"""Tests for the EDS design-token single source and the EDS UI lint (scripts/check_ui_spec.py)."""

from __future__ import annotations

import colorsys
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest

from eprjphys.report import design_tokens as dt
from script_loader import load_script_module

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def lint() -> Iterator[ModuleType]:
    with load_script_module(
        REPO_ROOT / "scripts" / "check_ui_spec.py", module_name="check_ui_spec"
    ) as module:
        yield module


def _rgb(hex_colour: str) -> tuple[float, float, float]:
    h = hex_colour.lstrip("#")
    assert len(h) == 6, hex_colour
    r, g, b = (int(h[i : i + 2], 16) / 255 for i in (0, 2, 4))
    return r, g, b


def _luminance(hex_colour: str) -> float:
    def lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (lin(c) for c in _rgb(hex_colour))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a: str, b: str) -> float:
    la, lb = _luminance(a), _luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


THEMES = {"light": dt.EDS_TOKENS_LIGHT, "dark": dt.EDS_TOKENS_DARK}
SURFACES = (
    "--bg-dialog",
    "--bg-recessed",
    "--bg-toolbar",
    "--bg-header",
    "--bg-control",
    "--bg-control-hover",
    "--bg-control-active",
)
VERDICTS = ("pass", "warn", "fail", "skipped", "waived")


# ---------------------------------------------------------------------------
# Token source
# ---------------------------------------------------------------------------


def test_css_is_wrapped_in_markers_and_has_both_themes() -> None:
    css = dt.EDS_TOKENS_CSS
    assert css.startswith(dt.EDS_TOKENS_BEGIN + "\n")
    assert css.endswith(dt.EDS_TOKENS_END + "\n")
    assert ':root,\n[data-theme="light"] {' in css
    assert '[data-theme="dark"] {' in css
    assert "color-scheme: light;" in css and "color-scheme: dark;" in css
    assert "\r" not in css
    assert "url(" not in css and "http" not in css  # zero external URLs in the iframe


def test_declared_css_variables_match_token_names() -> None:
    declared = set(re.findall(r"^\s*(--[a-z0-9-]+)\s*:", dt.EDS_TOKENS_CSS, re.M))
    assert declared == set(dt.EDS_TOKEN_NAMES)
    assert set(dt.EDS_TOKENS_LIGHT) == set(dt.EDS_TOKENS_DARK)
    assert list(dt.EDS_TOKENS_LIGHT) == list(dt.EDS_TOKENS_DARK)
    assert not set(dt.EDS_TOKENS_INVARIANT) & set(dt.EDS_TOKENS_LIGHT)
    assert set(dt.EDS_TOKEN_NAMES) == set(dt.EDS_TOKENS_INVARIANT) | set(dt.EDS_TOKENS_LIGHT)
    # every var() reference inside the block resolves to a token
    for ref in re.findall(r"var\((--[a-z0-9-]+)\)", dt.EDS_TOKENS_CSS):
        assert ref in dt.EDS_TOKEN_NAMES, ref


def test_four_independent_semantic_channels_present() -> None:
    groups = dt.EDS_TOKEN_GROUPS
    for v in VERDICTS:
        for suffix in ("", "-on", "-fg", "-bg", "-border"):
            assert f"--verdict-{v}{suffix}" in groups["verdict"]
    for c in ("added", "removed", "modified", "unchanged"):
        assert f"--change-{c}" in groups["change"]
        assert f"--change-{c}-fg" in groups["change"]
    assert set(groups["quality"]) == {
        "--quality-improved",
        "--quality-degraded",
        "--quality-neutral",
    }
    for i in ("--int-selected", "--int-selected-bg", "--int-hover-bg", "--int-focus"):
        assert i in groups["interaction"]
    # channels never share a token
    channel_sets = [set(groups[k]) for k in ("verdict", "change", "quality", "interaction")]
    for i, a in enumerate(channel_sets):
        for b in channel_sets[i + 1 :]:
            assert not a & b


def test_plan_verdict_hues_and_jlc_accent() -> None:
    inv = dt.EDS_TOKENS_INVARIANT
    assert inv["--verdict-pass"] == "#52C41A"
    assert inv["--verdict-warn"] == "#FAAD14"
    assert inv["--verdict-fail"] == "#FF4D4F"
    assert inv["--verdict-waived"] == "#722ED1"
    for theme in THEMES.values():
        assert theme["--accent"] == "#0958D9"
    assert dt.EDS_TOKENS_LIGHT["--int-selected"] == "#096DD9"
    assert dt.EDS_TOKENS_DARK["--int-selected"] == "#69B1FF"


def test_type_scale_spacing_radius_rows() -> None:
    inv = dt.EDS_TOKENS_INVARIANT
    assert [inv[k] for k in ("--fs-meta", "--fs-body", "--fs-section", "--fs-title")] == [
        "11px",
        "12px",
        "13px",
        "15px",
    ]
    assert 20 <= int(inv["--fs-display"].removesuffix("px")) <= 24
    assert 20 <= int(inv["--fs-display-lg"].removesuffix("px")) <= 24
    assert inv["--num-variant"] == "tabular-nums"
    assert inv["--font-ui"].startswith('"Microsoft YaHei"')
    for k in ("--sp-1", "--sp-2", "--sp-3", "--sp-4", "--sp-6"):
        assert int(inv[k].removesuffix("px")) % 4 == 0
    assert inv["--radius"] == "2px"
    assert (inv["--row-h-compact"], inv["--row-h"]) == ("24px", "28px")
    assert (inv["--rail-w"], inv["--inspector-w"]) == ("48px", "320px")
    assert (inv["--target-min"], inv["--status-h"]) == ("24px", "26px")
    sizes = [float(s) for s in re.findall(r"(\d+(?:\.\d+)?)px", " ".join(
        v for k, v in inv.items() if k.startswith("--fs-")
    ))]
    assert min(sizes) >= 11


@pytest.mark.parametrize("theme_name", sorted(THEMES))
def test_text_contrast_at_least_4_5(theme_name: str) -> None:
    t = THEMES[theme_name]
    text_tokens = [
        "--text-primary",
        "--text-secondary",
        "--text-muted",
        "--accent-fg",
        "--info-fg",
        "--quality-improved",
        "--quality-degraded",
        "--quality-neutral",
        *(f"--verdict-{v}-fg" for v in VERDICTS),
        *(f"--change-{c}-fg" for c in ("added", "removed", "modified", "unchanged")),
    ]
    failures = []
    for fg in text_tokens:
        for bg in SURFACES:
            ratio = _contrast(t[fg], t[bg])
            if ratio < 4.5:
                failures.append(f"{fg} on {bg}: {ratio:.2f}")
    for v in VERDICTS:
        ratio = _contrast(t[f"--verdict-{v}-fg"], t[f"--verdict-{v}-bg"])
        if ratio < 4.5:
            failures.append(f"verdict {v} fg on bg: {ratio:.2f}")
    info_ratio = _contrast(t["--info-fg"], t["--info-bg"])
    if info_ratio < 4.5:
        failures.append(f"--info-fg on --info-bg: {info_ratio:.2f}")
    for role in ("a", "b"):
        ratio = _contrast(t[f"--role-{role}-fg"], t[f"--role-{role}-bg"])
        if ratio < 4.5:
            failures.append(f"role {role}: {ratio:.2f}")
    assert not failures, failures


@pytest.mark.parametrize("theme_name", sorted(THEMES))
def test_accent_fill_and_focus_contrast(theme_name: str) -> None:
    t = THEMES[theme_name]
    failures = []
    for fill in ("--accent", "--accent-hover", "--accent-active"):
        ratio = _contrast(t["--accent-on"], t[fill])
        if ratio < 4.5:
            failures.append(f"--accent-on on {fill}: {ratio:.2f}")
    for bg in (*SURFACES, "--bg-control"):
        ratio = _contrast(t["--int-focus"], t[bg])
        if ratio < 3.0:
            failures.append(f"--int-focus on {bg}: {ratio:.2f}")
    assert not failures, failures


@pytest.mark.parametrize("theme_name", sorted(THEMES))
def test_control_border_and_selection_contrast(theme_name: str) -> None:
    t = THEMES[theme_name]
    adjacent_surfaces = (
        *SURFACES,
        "--bg-control",
        "--bg-control-hover",
        "--bg-control-active",
        "--int-selected-bg",
    )
    failures = []
    for token in ("--border-control", "--border-control-hi", "--int-selected"):
        for bg in adjacent_surfaces:
            ratio = _contrast(t[token], t[bg])
            if ratio < 3.0:
                failures.append(f"{token} on {bg}: {ratio:.2f}")
    assert not failures, failures


def test_verdict_badge_ink_contrast() -> None:
    inv = dt.EDS_TOKENS_INVARIANT
    for v in VERDICTS:
        assert _contrast(inv[f"--verdict-{v}"], inv[f"--verdict-{v}-on"]) >= 4.5, v
    assert _contrast(inv["--pcb-text"], inv["--pcb-bg"]) >= 4.5


def test_pcb_canvas_is_dark_in_both_themes() -> None:
    inv = dt.EDS_TOKENS_INVARIANT
    for k in ("--pcb-bg", "--pcb-board", "--pcb-grid"):
        assert _luminance(inv[k]) < 0.05, k
    assert all(not k.startswith("--pcb-") for k in dt.EDS_TOKENS_LIGHT)


def test_heatmap_is_sequential_and_monotonic() -> None:
    inv = dt.EDS_TOKENS_INVARIANT
    stops = [inv[f"--heat-{i}"] for i in range(9)]
    lum = [_luminance(s) for s in stops]
    assert lum == sorted(lum) and len(set(lum)) == len(lum)
    assert lum[0] < 0.01 and lum[-1] > 0.8


def test_version_roles_are_neutral() -> None:
    for t in THEMES.values():
        for k in ("--role-a-bg", "--role-a-border", "--role-b-bg", "--role-b-border"):
            _, _, s = colorsys.rgb_to_hls(*_rgb(t[k]))
            assert s < 0.05, (k, t[k])


def test_extract_token_block_roundtrip() -> None:
    doc = "<style>\r\n" + dt.EDS_TOKENS_CSS.replace("\n", "\r\n") + ".x{}\r\n</style>"
    assert dt.extract_token_block(doc) == dt.EDS_TOKENS_CSS
    assert dt.extract_token_block("<style></style>") is None


# ---------------------------------------------------------------------------
# UI lint
# ---------------------------------------------------------------------------


def _write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _clean_repo(root: Path) -> None:
    _write(
        root,
        "jlc-extension/iframe/src/shell.css",
        ".a { font-size: var(--fs-meta); color: var(--accent); }\n",
    )
    _write(
        root,
        "jlc-extension/iframe/src/app.js",
        "const body = { repo_root: x, board_path: y };\n"
        "fetch('/api?repo_root=' + r);\n"
        "el.innerHTML = `<span>工程目录</span><details data-eds-tech>repo_root ${p}</details>`;\n"
        "ctx.font = '11px sans-serif';\n",
    )
    _write(
        root,
        "jlc-extension/iframe/index.html",
        "<!DOCTYPE html><html><head><style>\n"
        + dt.EDS_TOKENS_CSS
        + "body { font-size: 12px; }\n</style></head><body>"
        "<div data-eds-tech><code>GFM</code></div><p>锁剩余 1 小时 52 分</p>"
        "<script>const k = 'board_path';</script></body></html>\n",
    )
    _write(
        root,
        "src/eprjphys/vcs/visual_diff.py",
        '"""Report with #fff in a docstring is fine."""\n'
        "from eprjphys.report.design_tokens import EDS_TOKENS_CSS\n"
        "CSS = EDS_TOKENS_CSS + '.t { font-size: 12px; }'\n"
        "KEY = 'repo_root'\n",
    )


def _rules(report: dict[str, object]) -> list[str]:
    violations = report["violations"]
    assert isinstance(violations, list)
    return sorted(v["rule"] for v in violations)


def test_lint_clean_fixture_passes(tmp_path: Path, lint: ModuleType) -> None:
    _clean_repo(tmp_path)
    report = lint.check_ui_spec(tmp_path)
    assert report["ok"], report["violations"]
    assert lint.main(["--root", str(tmp_path)]) == 0


def test_lint_flags_each_rule(tmp_path: Path, lint: ModuleType) -> None:
    _clean_repo(tmp_path)
    _write(
        tmp_path,
        "jlc-extension/iframe/src/bad.css",
        ".a { font-size: 10px; color: #FF0000; }\n"
        ".b { font: 600 9.5px/1 var(--font-ui); background: #abc; }\n"
        ".ok { color: #123456; } /* eds-allow: hex */\n"
        "#add-btn { color: var(--accent); }\n",
    )
    _write(
        tmp_path,
        "jlc-extension/iframe/src/bad.js",
        "showBanner('请先填写 仓库目录 (repo_root)', 'warn');\n"
        "el.innerHTML = '<button title=\"TTL 7200s\">复制</button><span>SHA-256 校验</span>';\n"
        "el.style.fontSize = '10px';\n"
        "log('GFM export'); // eds-allow: term\n",
    )
    report = lint.check_ui_spec(tmp_path)
    assert _rules(report) == sorted(
        ["FONT_SIZE_TOO_SMALL"] * 3
        + ["RAW_HEX_COLOUR"] * 2
        + ["FORBIDDEN_TERM"] * 3
    )
    assert lint.main(["--root", str(tmp_path)]) == 1
    assert lint.main(["--root", str(tmp_path), "--report-only"]) == 0


def test_lint_token_block_mismatch_and_missing(tmp_path: Path, lint: ModuleType) -> None:
    _clean_repo(tmp_path)
    index = tmp_path / "jlc-extension/iframe/index.html"
    index.write_text(
        index.read_text(encoding="utf-8").replace("--fs-body: 12px", "--fs-body: 13px"),
        encoding="utf-8",
    )
    _write(tmp_path, "src/eprjphys/vcs/visual_diff.py", "CSS = ':root { }'\n")
    report = lint.check_ui_spec(tmp_path)
    assert _rules(report) == ["TOKEN_BLOCK_MISMATCH", "TOKEN_BLOCK_MISSING"]
    _write(tmp_path, "jlc-extension/iframe/index.html", "<html><body></body></html>\n")
    assert "TOKEN_BLOCK_MISSING" in _rules(lint.check_ui_spec(tmp_path))


def test_lint_python_report_strings(tmp_path: Path, lint: ModuleType) -> None:
    _clean_repo(tmp_path)
    _write(
        tmp_path,
        "src/eprjphys/vcs/visual_diff.py",
        "from eprjphys.report.design_tokens import EDS_TOKENS_CSS\n"
        "# a comment with #ff0000 is not a string\n"
        "def f(v):\n"
        "    return f'<text font-size=\"9\" fill=\"#22c55e\">{v}</text><p>TTL 剩余</p>'\n",
    )
    assert _rules(lint.check_ui_spec(tmp_path)) == [
        "FONT_SIZE_TOO_SMALL",
        "FORBIDDEN_TERM",
        "RAW_HEX_COLOUR",
    ]


def test_lint_python_fstring_preserves_data_eds_tech(tmp_path: Path, lint: ModuleType) -> None:
    _clean_repo(tmp_path)
    _write(
        tmp_path,
        "src/eprjphys/vcs/visual_diff.py",
        "from eprjphys.report.design_tokens import EDS_TOKENS_CSS\n"
        "def ok(x):\n"
        "    return f'<details data-eds-tech><span>{x}</span> TTL GFM SHA-256</details>'\n",
    )
    report = lint.check_ui_spec(tmp_path)
    assert report["ok"], report["violations"]

    _write(
        tmp_path,
        "src/eprjphys/vcs/visual_diff.py",
        "from eprjphys.report.design_tokens import EDS_TOKENS_CSS\n"
        "def bad(x):\n"
        "    return f'<details><span>{x}</span> SHA-256 校验</details>'\n",
    )
    assert _rules(lint.check_ui_spec(tmp_path)) == ["FORBIDDEN_TERM"]


def test_lint_runs_on_real_repo_in_report_only_mode(lint: ModuleType) -> None:
    assert lint.main(["--root", str(REPO_ROOT), "--report-only", "--max-lines", "0"]) == 0


def test_dialog_tokens_and_html_assets_share_eds_tokens() -> None:
    from eprjphys.report.html_assets import HTML_REPORT_CSS

    for token in ("--dialog-radius", "--drawer-w", "--drawer-side-w"):
        assert token in dt.EDS_TOKENS_INVARIANT
    for theme in THEMES.values():
        for token in ("--dialog-backdrop", "--dialog-border", "--dialog-shadow"):
            assert token in theme
    assert HTML_REPORT_CSS.startswith(dt.EDS_TOKENS_CSS)
    assert "url(" not in HTML_REPORT_CSS and "http" not in HTML_REPORT_CSS


def test_lint_flags_native_browser_dialogs_and_missing_html_assets_tokens(
    tmp_path: Path, lint: ModuleType
) -> None:
    _clean_repo(tmp_path)
    _write(
        tmp_path,
        "jlc-extension/iframe/src/js/bad_dialog.js",
        "// window.confirm('comment is ignored')\n"
        "const label = 'window.prompt(string is ignored)';\n"
        "const a = window.prompt('Name?');\n"
        "const b = window.confirm('Sure?');\n",
    )
    _write(
        tmp_path,
        "src/eprjphys/report/html_assets.py",
        "HTML_REPORT_CSS = ':root { --bg: #000; }'\n",
    )
    report = lint.check_ui_spec(tmp_path)
    assert _rules(report) == [
        "NATIVE_BROWSER_DIALOG",
        "NATIVE_BROWSER_DIALOG",
        "TOKEN_BLOCK_MISSING",
    ]


def test_check_ui_spec_runs_stdlib_only_without_yaml(tmp_path: Path) -> None:
    script = REPO_ROOT / "scripts" / "check_ui_spec.py"
    runner = (
        "import runpy, sys\n"
        "class _BlockYaml:\n"
        "    def find_spec(self, fullname, path=None, target=None):\n"
        "        if fullname == 'yaml' or fullname.startswith('yaml.'):\n"
        "            raise ModuleNotFoundError(\"No module named 'yaml'\")\n"
        "        return None\n"
        "sys.meta_path.insert(0, _BlockYaml())\n"
        "sys.argv = sys.argv[1:]\n"
        "runpy.run_path(sys.argv[0], run_name='__main__')\n"
    )
    clean = subprocess.run(
        [sys.executable, "-I", "-c", runner, str(script), "--root", str(REPO_ROOT)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert clean.returncode == 0, clean.stdout + clean.stderr
    assert "PASSED" in clean.stdout

    # Verify token mismatch detection works identically under stdlib-only execution.
    _clean_repo(tmp_path)
    tokens_rel = Path("src/eprjphys/report/design_tokens.py")
    tokens_dst = tmp_path / tokens_rel
    tokens_dst.parent.mkdir(parents=True, exist_ok=True)
    tokens_dst.write_text((REPO_ROOT / tokens_rel).read_text(encoding="utf-8"), encoding="utf-8")
    index = tmp_path / "jlc-extension/iframe/index.html"
    index.write_text(
        index.read_text(encoding="utf-8").replace("--fs-body: 12px", "--fs-body: 13px"),
        encoding="utf-8",
    )
    mismatch = subprocess.run(
        [sys.executable, "-I", "-c", runner, str(script), "--root", str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert mismatch.returncode == 1
    assert "TOKEN_BLOCK_MISMATCH" in mismatch.stdout


def test_lint_flags_css_opacity_below_one_on_non_disabled_selectors(
    tmp_path: Path, lint: ModuleType
) -> None:
    _clean_repo(tmp_path)
    _write(
        tmp_path,
        "jlc-extension/iframe/src/opacity_test.css",
        ".pending { opacity: 0.74; }\n"
        ".hover:not(:disabled) { opacity: .8; }\n"
        ".ok-full { opacity: 1; }\n"
        "button:disabled, select:disabled { opacity: 0.5; }\n"
        ".form :is(input, select):disabled { opacity: .55; }\n"
        "@keyframes pulse { 50% { opacity: 0.35; } }\n"
        ".allowed { opacity: 0.6; } /* eds-allow: opacity */\n"
        ".svg-box { fill-opacity: 0.18; }\n",
    )
    report = lint.check_ui_spec(tmp_path)
    assert _rules(report) == ["OPACITY_BELOW_ONE", "OPACITY_BELOW_ONE"]
    lines = [v["line"] for v in report["violations"]]
    assert lines == [1, 2]


