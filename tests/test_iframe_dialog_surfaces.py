"""Regression tests: modal surfaces in the iframe must never render transparent.

Root cause of the "导出引脚表" (pinout preview) transparency bug: the dialog was styled
inline with ``var(--bg-elevated)`` / ``var(--border)`` / ``var(--radius-md)``, none of
which exist in the EDS token set. An undefined custom property makes ``background``
compute to ``transparent`` (and ``border`` to ``none``), so the modal and its table
header showed the workbench straight through.

These tests guard the whole class of bug:

1. every ``var(--x)`` without a fallback in the assembled iframe resolves to a defined
   custom property (static, always runs);
2. native ``<dialog>`` and the pinout preview surfaces are backed by opaque EDS tokens in
   both light and dark themes;
3. the pinout preview no longer styles itself inline;
4. optional real-browser check (Playwright + Chrome) that the opened preview's computed
   background is fully opaque in both themes.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from eprjphys.report.design_tokens import (
    EDS_TOKEN_NAMES,
    EDS_TOKENS_DARK,
    EDS_TOKENS_INVARIANT,
    EDS_TOKENS_LIGHT,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
IFRAME_DIR = REPO_ROOT / "jlc-extension" / "iframe"
IFRAME_HTML = IFRAME_DIR / "index.html"
SHELL_CSS = IFRAME_DIR / "src" / "css" / "shell.css"
PINOUT_JS = IFRAME_DIR / "src" / "js" / "physics_pinout.js"

_VAR_USE_RE = re.compile(r"var\(\s*(--[A-Za-z0-9_-]+)\s*(,)?")
_VAR_DEF_RE = re.compile(r"(--[A-Za-z0-9_-]+)\s*:")
# Custom properties assigned at runtime (EDS.attachSplitter cssVar, style.setProperty).
_RUNTIME_VAR_RES = (
    re.compile(r"cssVar\s*:\s*['\"](--[A-Za-z0-9_-]+)['\"]"),
    re.compile(r"setProperty\(\s*['\"](--[A-Za-z0-9_-]+)['\"]"),
)


def _undefined_var_uses(text: str) -> dict[str, list[int]]:
    defined = set(_VAR_DEF_RE.findall(text))
    for rx in _RUNTIME_VAR_RES:
        defined.update(rx.findall(text))
    missing: dict[str, list[int]] = {}
    for m in _VAR_USE_RE.finditer(text):
        name, has_fallback = m.group(1), m.group(2)
        if has_fallback or name in defined:
            continue
        missing.setdefault(name, []).append(text.count("\n", 0, m.start()) + 1)
    return missing


def _css_rule_body(css: str, selector: str) -> str:
    """Concatenate (in cascade order) every rule block whose selector list contains *selector*."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    bodies = [
        m.group(2)
        for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css)
        if selector in [s.strip() for s in m.group(1).split(",")]
    ]
    assert bodies, f"no CSS rule for selector {selector!r} in {SHELL_CSS.name}"
    return "\n".join(bodies)


def _background_token(body: str) -> str:
    hits = re.findall(r"background(?:-color)?\s*:\s*var\(\s*(--[A-Za-z0-9_-]+)\s*\)", body)
    assert hits, f"background must be an EDS var(--token), got block:\n{body}"
    return hits[-1]


def _is_opaque(value: str) -> bool:
    v = value.strip().lower()
    if re.fullmatch(r"#[0-9a-f]{3}|#[0-9a-f]{6}", v):
        return True
    if re.fullmatch(r"#[0-9a-f]{8}", v):
        return v.endswith("ff")
    if re.fullmatch(r"#[0-9a-f]{4}", v):
        return v.endswith("f")
    m = re.fullmatch(r"rgba?\(([^)]*)\)", v)
    if m:
        parts = [p.strip() for p in re.split(r"[,/\s]+", m.group(1)) if p.strip()]
        return len(parts) == 3 or float(parts[3].rstrip("%")) >= (100 if "%" in parts[3] else 1)
    return False


def _token_value(name: str, theme: str) -> str:
    table = EDS_TOKENS_DARK if theme == "dark" else EDS_TOKENS_LIGHT
    value = table.get(name, EDS_TOKENS_INVARIANT.get(name))
    assert value is not None, f"{name} is not an EDS token"
    return value


# ---------------------------------------------------------------------------
# 1. No undefined custom properties anywhere in the shipped iframe
# ---------------------------------------------------------------------------


def test_scanner_flags_undefined_token_like_the_original_bug() -> None:
    sample = (
        ":root { --bg-dialog: #fff; }\n"
        "dialog { background: var(--bg-dialog); }\n"
        "x.style.cssText = 'background:var(--bg-elevated)';\n"
        ".ok { color: var(--nope, red); }\n"
        "EDS.attachSplitter(h, { cssVar: '--split-h' }); .s { flex: 0 0 var(--split-h); }\n"
    )
    assert _undefined_var_uses(sample) == {"--bg-elevated": [3]}


def test_iframe_has_no_undefined_css_custom_properties() -> None:
    missing = _undefined_var_uses(IFRAME_HTML.read_text(encoding="utf-8"))
    assert not missing, (
        "iframe/index.html uses CSS custom properties that are never defined; an undefined "
        "var() makes background/border fall back to transparent/none. Use an EDS token "
        "from eprjphys.report.design_tokens or add a fallback var(--x, ...). "
        f"Undefined (name -> lines): {missing}"
    )


# Runtime JS reads of tokens: getPropertyValue('--x') returns '' for an unknown name and
# canvas/SVG code then silently paints transparent or the previous colour.
_JS_TOKEN_READ_RE = re.compile(
    r"\b(?:getCssToken|readEdsToken|getPropertyValue|color)\(\s*['\"](--[A-Za-z0-9_-]+)['\"]\s*[,)]"
)
_JS_DYNAMIC_HEAT_RE = re.compile(r"['\"]--heat-['\"]\s*\+")


def test_js_token_reads_resolve_to_eds_tokens() -> None:
    text = IFRAME_HTML.read_text(encoding="utf-8")
    known = set(EDS_TOKEN_NAMES) | set(_VAR_DEF_RE.findall(text))
    unknown = {
        name: text.count("\n", 0, m.start()) + 1
        for m in _JS_TOKEN_READ_RE.finditer(text)
        if (name := m.group(1)) not in known
    }
    assert not unknown, f"JS reads undefined CSS tokens (name -> line): {unknown}"
    if _JS_DYNAMIC_HEAT_RE.search(text):
        missing = [f"--heat-{i}" for i in range(9) if f"--heat-{i}" not in EDS_TOKEN_NAMES]
        assert not missing, f"heat ramp tokens read as '--heat-' + i are undefined: {missing}"


# ---------------------------------------------------------------------------
# 2. Dialog surfaces resolve to opaque tokens in both themes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "selector",
    [
        "dialog",
        ".pinout-preview-dialog",
        ".pinout-preview-table-wrap",
        # sticky header: must be opaque or scrolled rows bleed through it
        ".pinout-preview-table th",
    ],
)
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_dialog_surfaces_use_opaque_tokens(selector: str, theme: str) -> None:
    css = SHELL_CSS.read_text(encoding="utf-8")
    token = _background_token(_css_rule_body(css, selector))
    value = _token_value(token, theme)
    assert _is_opaque(value), f"{selector} background {token}={value!r} is not opaque ({theme})"


def test_dialog_backdrop_dims_the_workbench() -> None:
    css = SHELL_CSS.read_text(encoding="utf-8")
    for selector in ("dialog::backdrop", ".pinout-preview-dialog::backdrop"):
        body = _css_rule_body(css, selector)
        m = re.search(r"background\s*:\s*rgba\([^)]*,\s*([0-9.]+)\s*\)", body)
        assert m and float(m.group(1)) >= 0.3, f"{selector} must dim the page behind the modal"


# ---------------------------------------------------------------------------
# 3. Pinout preview is styled by the stylesheet, not by inline var() strings
# ---------------------------------------------------------------------------


def test_pinout_preview_uses_stylesheet_classes_not_inline_styles() -> None:
    js = PINOUT_JS.read_text(encoding="utf-8")
    assert "style.cssText" not in js, "pinout dialog must not be styled inline"
    assert 'style="' not in js, "pinout preview markup must use CSS classes, not style=\"\""
    assert "'pinout-preview-dialog'" in js
    for cls in ("pinout-preview-head", "pinout-preview-table-wrap", "pinout-preview-table"):
        assert cls in js, cls
    built = IFRAME_HTML.read_text(encoding="utf-8")
    assert ".pinout-preview-dialog" in built, "rebuild iframe: python jlc-extension/build_iframe.py"


def test_rules_dialog_binds_before_shell_and_engine_startup() -> None:
    """Exercise the synchronous boot step even on CI without Playwright."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for dialog binding checks")
    js = IFRAME_DIR / "src" / "js"
    setup = """
'use strict';
const assert = require('node:assert/strict');
const document = new EventTarget(), window = {};
let maximized = false;
const dialog = {
  querySelector: () => null,
  classList: {toggle(name) {
    assert.equal(name, 'maximized');
    maximized = !maximized;
    return maximized;
  }},
};
const elements = {rulesModalBackdrop: new EventTarget(), btnRulesMaximize: new EventTarget()};
elements.rulesModalBackdrop.querySelector = sel => sel === '.jlc-rules-dialog' ? dialog : null;
const $ = id => elements[id] || null;
"""
    checks = """
bindDesignRulesModal();
elements.btnRulesMaximize.dispatchEvent(new Event('click'));
assert.equal(maximized, true);
elements.btnRulesMaximize.dispatchEvent(new Event('click'));
assert.equal(maximized, false);
"""
    subprocess.run(
        [node, "-"],
        input=setup
        + (js / "topology_styles.js").read_text(encoding="utf-8")
        + (js / "manifest_rules_editor.js").read_text(encoding="utf-8")
        + (js / "rules_config.js").read_text(encoding="utf-8")
        + checks,
        encoding="utf-8",
        check=True,
    )


# ---------------------------------------------------------------------------
# 4. Real browser: the opened preview is opaque (optional, needs Playwright + Chrome)
# ---------------------------------------------------------------------------

_BROWSER_PROBE = r"""
const assert = require('node:assert/strict');
const path = require('path');
const { readFileSync } = require('node:fs');
const { chromium } = require(process.env.PW_MODULE);

// Floating surfaces: [name, open(), close(), selector of the painted surface].
// Surfaces living in a side workbench first click that workbench's rail button.
const CLOSE_PINOUT = "document.getElementById('pinoutPreviewDialog').close()";
const SURFACES = [
  ['pinout', 'window.openPinoutPreview()', CLOSE_PINOUT, '#pinoutPreviewDialog'],
  ['pinout-th', 'window.openPinoutPreview()', CLOSE_PINOUT, '#pinoutPreviewDialog thead th'],
  ['engine-drawer', "document.getElementById('engineDrawer').showModal()",
    "document.getElementById('engineDrawer').close()", '#engineDrawer'],
  ['confirm', "document.getElementById('edsConfirmBackdrop').classList.add('open')",
    "document.getElementById('edsConfirmBackdrop').classList.remove('open')",
    '#edsConfirmBackdrop .eds-drawer'],
  ['connect', "document.getElementById('edsConnectBackdrop').classList.add('open')",
    "document.getElementById('edsConnectBackdrop').classList.remove('open')",
    '#edsConnectBackdrop .eds-drawer'],
  ['settings', "document.getElementById('edsSettingsBackdrop').classList.add('open')",
    "document.getElementById('edsSettingsBackdrop').classList.remove('open')",
    '#edsSettingsBackdrop .eds-drawer'],
  ['rules', "document.getElementById('btnRailRules').click()",
    "document.getElementById('btnRulesCloseX').click()", '.jlc-rules-dialog'],
  ['filter-preset', "document.getElementById('btnRailFilter').click();"
    + "document.getElementById('fltCustomModal').hidden = false",
    "document.getElementById('fltCustomModal').hidden = true", '.flt-modal-dialog'],
  ['silk-ext-link', "document.getElementById('btnRailSilkscreen').click();"
    + "document.getElementById('silkExtLinkModal').hidden = false",
    "document.getElementById('silkExtLinkModal').hidden = true", '#silkExtLinkModal .silk-modal'],
];

(async () => {
  const channel = process.env.PW_CHANNEL;
  const browser = await chromium.launch(channel ? { channel } : {});
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e.message).slice(0, 200)));
  await page.addInitScript(() => {
    const pin = (n, name, net) => ({ designator: 'U1', pin_number: n, pin_name: name, net });
    window.pinoutFixture = {
      ok: true,
      summary: { project_name: 'demo', total_components: 1, total_pins: 2, total_nets: 2 },
      pins: [pin('1', 'VCC', '3V3'), pin('2', 'GND', 'GND')],
      csv_full: 'designator,pin\nU1,1\n',
    };
    window.eda = {
      sch_ManufactureData: { getNetlistFile: async () => ({ components: [] }) },
      sys_ClientUrl: { request: async () => JSON.stringify({ ok: false }) },
    };
  });
  // Supply pinout data before the panel captures the transport API. Keep all
  // preview, download, dialog and toast handlers from the assembled panel.
  const html = readFileSync(path.resolve(process.argv[2]), 'utf8').replace(
    'function createTransportModule() {',
    `$& const request = bridgeRequest;
       bridgeRequest = (path, ...args) => path === '/api/v1/pinout/extract'
         ? Promise.resolve(window.pinoutFixture) : request(path, ...args);`
  );
  await page.route('**/*', route => route.request().resourceType() === 'document'
    ? route.fulfill({contentType: 'text/html; charset=utf-8', body: html}) : route.abort());
  await page.goto('http://dialog.test/');
  assert.deepEqual(errors, []);
  assert.ok(await page.evaluate(() => !!window.__EPRJPHYS_EDS__), 'panel boot aborted');
  // The close event is queued. It must not hide a drawer reopened in the same turn.
  await page.click('#connPill', { timeout: 5000 });
  await page.evaluate(async () => {
    const drawer = document.getElementById('engineDrawer');
    const closed = new Promise(done => drawer.addEventListener('close', done, { once: true }));
    document.getElementById('engineClose').click();
    document.getElementById('connPill').click();
    await closed;
  });
  await page.click('#engineClose', { timeout: 5000 });
  const surfaces = {};
  for (const theme of ['light', 'dark']) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme);
    for (const [name, openJs, closeJs, sel] of SURFACES) {
      await page.evaluate(openJs);
      const el = await page.waitForSelector(sel, { state: 'visible', timeout: 10000 })
        .catch(() => null);
      surfaces[theme + ':' + name] = el
        ? await el.evaluate((n) => getComputedStyle(n).backgroundColor) : 'NOT_VISIBLE';
      await page.evaluate(closeJs);
    }
  }

  // Interaction: a banner raised while a modal is open must be visible on top of it,
  // and must not survive closing the dialog.
  await page.evaluate(() => window.openPinoutPreview());
  await page.waitForSelector('#pinoutPreviewDialog[open]');
  await page.click('#btnPinoutDlCsv');
  const mirror = await page.waitForSelector('#pinoutPreviewDialog > .eds-dialog-banner',
    { state: 'visible', timeout: 10000 }).catch(() => null);
  const banner = mirror ? await mirror.evaluate((n) => {
    const r = n.getBoundingClientRect();
    const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
    return { onTop: !!hit && n.contains(hit), bg: getComputedStyle(n).backgroundColor };
  }) : null;
  await page.keyboard.press('Escape');
  // 'close' is dispatched asynchronously; give the cleanup listener a chance to run.
  await page.waitForFunction(() => !document.getElementById('pinoutPreviewDialog').open);
  await page.waitForTimeout(250);
  const leftover = await page.evaluate(
    () => document.querySelectorAll('.eds-dialog-banner').length);

  // Interaction: term-help tooltip hovered inside a modal is promoted to the top layer.
  await page.evaluate(() => window.openPinoutPreview());
  await page.waitForSelector('#pinoutPreviewDialog[open]');
  const termKey = await page.evaluate(() => {
    const any = document.querySelector('[data-term]');
    return any ? any.getAttribute('data-term') : null;
  });
  let tip = null;
  if (termKey) {
    await page.evaluate((k) => {
      const t = document.createElement('span');
      t.id = 'ttProbe'; t.className = 'eds-term-trigger'; t.tabIndex = 0;
      t.setAttribute('data-term', k); t.textContent = 'term';
      document.querySelector('#pinoutPreviewDialog .pinout-preview-head').appendChild(t);
    }, termKey);
    await page.hover('#ttProbe');
    await page.waitForTimeout(700);
    tip = await page.evaluate(() => {
      const n = document.getElementById('edsTermTip');
      return n ? { open: n.matches(':popover-open'), bg: getComputedStyle(n).backgroundColor }
        : null;
    });
  }
  console.log(JSON.stringify({ surfaces, banner, leftover, termKey, tip, errors }));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(2); });
"""


def test_copper_tree_only_previews_presets() -> None:
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch(
                channel=os.getenv("EPRJPHYS_PLAYWRIGHT_CHANNEL", "chrome")
            )
        except pw.Error as exc:
            if "Executable doesn't exist" in str(exc) or "not found" in str(exc):
                pytest.skip("Chrome unavailable")
            raise
        page = browser.new_page()
        page.set_default_timeout(5000)
        page.goto(IFRAME_HTML.as_uri())
        page.evaluate("document.getElementById('btnRailRules').click()")
        page.click('[data-ruletab="power"]')
        preset = page.locator("#rulesPresetSelect")
        width = page.locator('[data-rdim="maxTraceWidthMm"]')
        width.fill("4.2")
        width.blur()
        for node, expected in [("dc_ir_2oz", "5.000"), ("dc_ir_1oz", "3.000")]:
            page.click(f'[data-rule-node="{node}"]')
            assert preset.input_value() == "custom"
            assert page.locator("#rulesEditorPane :is(input,select,button)").count() == 0
            row = page.locator("#rulesEditorPane tr").filter(has_text="最大线宽")
            assert row.locator("td").all_text_contents() == ["最大线宽", "4.200", expected, "mm"]
        page.click("#btnRulesApply")
        saved = page.evaluate("JSON.parse(localStorage.getItem('eprjphys_design_rules_v1'))")
        assert saved["preset"] == "custom" and saved["maxTraceWidthMm"] == 4.2
        assert saved["dropWarnPct"] == 3
        preset.select_option("high_current_2oz")
        assert width.input_value() == "5.000"
        page.click('[data-rule-node="dc_ir_1oz"]')
        page.click('[data-ruletab="power"]')
        assert preset.input_value() == "high_current_2oz"
        assert width.input_value() == "5.000"
        page.click("#btnRulesCancel")
        page.evaluate("document.getElementById('btnRailRules').click()")
        assert width.input_value() == "4.200"
        page.click('[data-ruletab="signal"]')
        page.locator("#wbRuleSearch").evaluate(
            "el => { el.value = '2 oz'; el.dispatchEvent(new Event('input')); }"
        )
        page.click('[data-rule-node="dc_ir_2oz"]')
        assert preset.input_value() == "custom"
        assert "只读预览" in page.inner_text("#rulesEditorPane")
        preset.select_option("high_speed_strict")
        assert page.input_value("#rulesProfileName") == "highSpeedStrict"
        browser.close()


def _find_playwright_module(node_bin: str) -> str | None:
    env_mod = os.environ.get("EPRJPHYS_PLAYWRIGHT_MODULE")
    if env_mod:
        return env_mod
    proc = subprocess.run(
        [node_bin, "-e", "process.stdout.write(require.resolve('playwright'))"],
        capture_output=True,
        text=True,
        check=False,
        cwd=REPO_ROOT,
    )
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else None


def test_floating_surfaces_are_opaque_in_real_browser(tmp_path: Path) -> None:
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node executable not available on PATH")
        return
    pw_module = _find_playwright_module(node_bin)
    if not pw_module:
        pytest.skip("playwright not resolvable (set EPRJPHYS_PLAYWRIGHT_MODULE to enable)")
        return
    probe = tmp_path / "probe.cjs"
    probe.write_text(_BROWSER_PROBE, encoding="utf-8")
    env = dict(os.environ, PW_MODULE=pw_module)
    env.setdefault("PW_CHANNEL", os.environ.get("EPRJPHYS_PLAYWRIGHT_CHANNEL") or "chrome")
    proc = subprocess.run(
        [node_bin, str(probe), str(IFRAME_HTML)],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        timeout=120,
    )
    if proc.returncode != 0 and "Executable doesn't exist" in (proc.stderr + proc.stdout):
        pytest.skip("no Chromium/Chrome available for Playwright")
    assert proc.returncode == 0, proc.stderr or proc.stdout
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert not result["errors"], result["errors"]
    see_through = {k: v for k, v in result["surfaces"].items() if not _is_opaque(v)}
    assert not see_through, f"floating surfaces are see-through/not shown: {see_through}"

    banner = result["banner"]
    assert banner, "banner raised from inside the pinout dialog is not rendered in the dialog"
    assert banner["onTop"], "banner is hidden behind the modal dialog's top layer"
    assert _is_opaque(banner["bg"]), banner
    assert result["leftover"] == 0, "mirrored dialog banner survived closing the dialog"

    if result["termKey"]:
        tip = result["tip"]
        assert tip and tip["open"], "term tooltip is not promoted to the top layer over a modal"
        assert _is_opaque(tip["bg"]), tip
