"""Regression tests for EDS form label helpers and accessible names across workbench panels."""

from __future__ import annotations

import json
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
IFRAME_DIR = REPO_ROOT / "jlc-extension" / "iframe"
IFRAME_HTML = IFRAME_DIR / "index.html"
SRC_DIR = IFRAME_DIR / "src"
SRC_JS = SRC_DIR / "js"
SRC_HTML = SRC_DIR / "html"


def _find_chrome() -> str | None:
    for candidate in ("/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"):
        if Path(candidate).is_file():
            return candidate
    return shutil.which("google-chrome") or shutil.which("chromium")


@pytest.mark.node
def test_eds_form_field_and_table_control_contract() -> None:
    """EDS.FormField and EDS.TableControl require explicit labels and emit valid H44/ARIA markup."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node executable not available on PATH")

    components_path = json.dumps(str(SRC_JS / "components.js"))
    script = f"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const sandbox = {{
  console,
  escapeHtml: (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
  edsNum: (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null),
  AppStore: {{ getMetricSpec: () => null, qualityDirection: () => 'neutral' }},
}};
vm.createContext(sandbox);
vm.runInContext(
  fs.readFileSync({components_path}, 'utf8') + '\\nthis.__EDS = EDS;',
  sandbox,
);
const EDS = sandbox.__EDS;
assert.equal(typeof EDS.FormField, 'function');
assert.equal(typeof EDS.TableControl, 'function');

// Explicit label required
assert.throws(() => EDS.FormField({{ id: 'x' }}), /requires a non-empty label/);
assert.throws(() => EDS.FormField({{ id: 'x', label: '   ' }}), /requires a non-empty label/);
assert.throws(() => EDS.TableControl({{ type: 'number' }}), /requires a non-empty label/);

// H44: <label for> + matching id
const nameHtml = EDS.FormField({{
  id: 'rulesProfileName',
  type: 'text',
  label: '名称:',
  labelClass: 'jlc-rules-form-label',
  className: 'jlc-rules-name-input',
  value: '1oz',
}});
assert.match(
  nameHtml,
  /<label class="jlc-rules-form-label" for="rulesProfileName">名称:<\\/label>/,
);
assert.match(nameHtml, /<input[^>]+id="rulesProfileName"[^>]+value="1oz"/);

// sr-only label
const srHtml = EDS.FormField({{
  id: 'wsRevEcnSearch',
  type: 'search',
  label: '筛选 ECN 变更',
  srOnly: true,
  className: 'ws-rev-search',
}});
assert.match(srHtml, /<label class="sr-only" for="wsRevEcnSearch">筛选 ECN 变更<\\/label>/);
assert.match(srHtml, /<input[^>]+id="wsRevEcnSearch"/);

// Auto-generated unique IDs when id omitted
const auto1 = EDS.FormField({{ label: '字段 A' }});
const auto2 = EDS.FormField({{ label: '字段 B' }});
const m1 = auto1.match(/for="(eds-field-\\d+)"/);
const m2 = auto2.match(/for="(eds-field-\\d+)"/);
assert.ok(m1 && m2 && m1[1] !== m2[1], 'auto-generated IDs must be unique');
assert.ok(auto1.includes('id="' + m1[1] + '"'));

// ARIA14 mode
const ariaHtml = EDS.FormField({{ mode: 'aria', label: '搜索 <A&B>', type: 'search' }});
assert.match(ariaHtml, /aria-label="搜索 &lt;A&amp;B&gt;"/);

// ARIA16 mode
const lbyHtml = EDS.FormField({{ labelledBy: 'hdr-1', type: 'text' }});
assert.match(lbyHtml, /aria-labelledby="hdr-1"/);

// TableControl row + col context
const tcInput = EDS.TableControl({{
  type: 'number',
  step: '0.02',
  min: '0',
  rowLabel: '导线宽度',
  colLabel: '最小',
  value: 0,
  attrs: {{ 'data-rdim': 'minTraceWidthMm' }},
  suffixHtml: ' %',
}});
assert.match(tcInput, /aria-label="导线宽度 - 最小"/);
assert.match(tcInput, /value="0"/);
assert.match(tcInput, /min="0"/);
assert.match(tcInput, /data-rdim="minTraceWidthMm"/);
assert.ok(tcInput.endsWith(' %'));

// TableControl select
const tcSelect = EDS.TableControl({{
  tag: 'select',
  rowLabel: '鼠标左键单击',
  colLabel: '绑定功能',
  optionsHtml: '<option value="select">选中</option>',
}});
assert.match(tcSelect, /<select[^>]+aria-label="鼠标左键单击 - 绑定功能"[^>]*><option/);
"""
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout


class _FormAuditParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.label_stack: list[dict[str, object]] = []
        self.labels_by_for: dict[str, str] = {}
        self.controls: list[dict[str, object]] = []
        self.ids: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        el_id = attr_map.get("id", "").strip()
        if el_id:
            self.ids.append(el_id)
        if tag == "label":
            self.label_stack.append(
                {
                    "for": attr_map.get("for", "").strip(),
                    "class": attr_map.get("class", ""),
                    "text": [],
                }
            )
        elif tag in ("input", "select", "textarea"):
            if attr_map.get("type", "").lower() == "hidden":
                return
            self.controls.append(
                {
                    "tag": tag,
                    "id": el_id,
                    "type": attr_map.get("type", ""),
                    "aria_label": attr_map.get("aria-label", "").strip(),
                    "aria_labelledby": attr_map.get("aria-labelledby", "").strip(),
                    "wrapped_in_label": bool(self.label_stack),
                    "wrapper_ref": self.label_stack[-1] if self.label_stack else None,
                }
            )

    def handle_data(self, data: str) -> None:
        for lbl in self.label_stack:
            lbl["text"].append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "label" and self.label_stack:
            lbl = self.label_stack.pop()
            text = " ".join("".join(lbl["text"]).split())
            lbl["resolved_text"] = text
            target = str(lbl["for"])
            if target:
                self.labels_by_for[target] = text


def test_ws_physics_html_controls_have_programmatic_labels() -> None:
    """Every input/select/textarea in ws_physics.html has a programmatic label and unique ID."""
    html = (SRC_HTML / "ws_physics.html").read_text(encoding="utf-8")
    parser = _FormAuditParser()
    parser.feed(html)

    # No duplicate IDs
    dups = [i for i in set(parser.ids) if parser.ids.count(i) > 1]
    assert not dups, f"Duplicate IDs in ws_physics.html: {dups}"

    # Specific semantic <label for> requirements
    for ctrl_id in ("railSelect", "inputCurrent", "dxSelect", "intentPathInput"):
        assert parser.labels_by_for.get(ctrl_id), (
            f"Missing <label for={ctrl_id!r}> in ws_physics.html"
        )

    unlabeled = []
    for ctrl in parser.controls:
        el_id = str(ctrl["id"])
        has_for = bool(el_id and parser.labels_by_for.get(el_id))
        wrapper = ctrl["wrapper_ref"]
        has_wrap = bool(wrapper and str(wrapper.get("resolved_text", "")).strip())
        has_aria = bool(ctrl["aria_label"] or ctrl["aria_labelledby"])
        if not (has_for or has_wrap or has_aria):
            unlabeled.append(ctrl)
    assert not unlabeled, f"Unlabeled controls in ws_physics.html: {unlabeled}"


@pytest.mark.browser
def test_rules_modal_and_workbench_controls_in_real_browser() -> None:
    """Every visible input/select/textarea in Design Rules modal and workbench panels has a name."""
    chrome = _find_chrome()
    if not chrome:
        pytest.skip("Chrome/Chromium executable not found")
    playwright_sync = pytest.importorskip("playwright.sync_api")

    audit_js = """
    (rootSelector) => {
      const root = rootSelector ? document.querySelector(rootSelector) : document;
      if (!root) return { missing: [], dupIds: [], total: 0 };
      const isVisible = (el) => {
        if (!el || !el.isConnected) return false;
        if (el.hidden || el.type === 'hidden') return false;
        const style = window.getComputedStyle(el);
        if (style.display === 'none' || style.visibility === 'hidden') return false;
        const rect = el.getBoundingClientRect();
        return rect.width > 0 && rect.height > 0;
      };
      const getAccessibleName = (el) => {
        const ariaLabel = (el.getAttribute('aria-label') || '').trim();
        if (ariaLabel) return ariaLabel;
        const labelledBy = (el.getAttribute('aria-labelledby') || '').trim();
        if (labelledBy) {
          const text = labelledBy.split(/\\s+/)
            .map((id) => document.getElementById(id)?.textContent?.trim() || '')
            .filter(Boolean)
            .join(' ');
          if (text) return text;
        }
        if (el.labels && el.labels.length > 0) {
          const text = Array.from(el.labels)
            .map((lbl) => (lbl.textContent || '').trim())
            .filter(Boolean)
            .join(' ');
          if (text) return text;
        }
        const closestLabel = el.closest('label');
        if (closestLabel && (closestLabel.textContent || '').trim()) {
          return closestLabel.textContent.trim();
        }
        return '';
      };
      const controls = Array.from(
        root.querySelectorAll('input, select, textarea')
      ).filter(isVisible);
      const missing = [];
      for (const el of controls) {
        if (!getAccessibleName(el)) {
          missing.push({
            tag: el.tagName.toLowerCase(),
            type: el.getAttribute('type') || '',
            id: el.id || '',
            cls: el.className || '',
            html: el.outerHTML.slice(0, 160),
          });
        }
      }
      const idCounts = new Map();
      for (const el of root.querySelectorAll('[id]')) {
        idCounts.set(el.id, (idCounts.get(el.id) || 0) + 1);
      }
      const dupIds = Array.from(idCounts.entries())
        .filter(([, cnt]) => cnt > 1)
        .map(([id]) => id);
      return { missing, dupIds, total: controls.length };
    }
    """

    with playwright_sync.sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=chrome,
            headless=True,
            args=["--no-sandbox", "--disable-gpu"],
        )
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.set_default_timeout(5000)
        page.goto(IFRAME_HTML.as_uri(), wait_until="load")

        # 1. Physics panel: reveal parameter bar (hidden in empty standard state) and verify labels
        page.evaluate(
            "() => { document.body.classList.remove('wb-standard'); "
            "document.getElementById('edsApp')?.classList.remove('std-empty', 'std-physics'); }"
        )
        phy_audit = page.evaluate(audit_js, "#edsApp")
        assert not phy_audit["missing"], f"Unlabeled controls in ws_physics: {phy_audit['missing']}"
        assert not phy_audit["dupIds"], f"Duplicate IDs in ws_physics: {phy_audit['dupIds']}"

        # Verify label[for] linkage on physics parameter bar
        assert page.evaluate(
            "() => document.getElementById('railSelect').labels[0]?.textContent?.trim()"
        ) == "网络"
        page.click('label[for="inputCurrent"]')
        assert page.evaluate("() => document.activeElement?.id") == "inputCurrent"

        page.click("#btnAdvToggle")
        page.click('label[for="dxSelect"]')
        assert page.evaluate("() => document.activeElement?.id") == "dxSelect"
        adv_audit = page.evaluate(audit_js, "#edsApp")
        assert not adv_audit["missing"], f"Unlabeled controls in advBar: {adv_audit['missing']}"

        # 2. Design Rules modal: open and audit every tab and tree node
        page.evaluate("() => document.getElementById('btnRailRules').click()")
        page.wait_for_selector("#rulesModalBackdrop.open")

        # Clicking <label for="rulesProfileName"> and <label for="rulesUnitSelect"> focuses them
        page.click('label[for="rulesProfileName"]')
        assert page.evaluate("() => document.activeElement?.id") == "rulesProfileName"
        page.click('label[for="rulesUnitSelect"]')
        assert page.evaluate("() => document.activeElement?.id") == "rulesUnitSelect"

        # Audit every top tab and every tree node inside Design Rules modal
        tabs = ["manage", "power", "signal", "via", "layout", "signoff", "intent", "canvas"]
        all_missing: list[dict[str, object]] = []
        all_dups: dict[str, list[str]] = {}
        for tab in tabs:
            tab_btn = page.locator(f'#rulesTopTabs [data-ruletab="{tab}"]')
            if tab_btn.count() == 0:
                continue
            tab_btn.click()
            # Expand collapsed tree groups so all nodes are reachable
            page.evaluate(
                "() => document.querySelectorAll('#rulesTreePane .collapsed')"
                ".forEach(el => el.classList.remove('collapsed'))"
            )
            node_ids = page.evaluate(
                "() => Array.from(document.querySelectorAll('#rulesTreePane [data-rule-node]'))"
                ".map(el => el.getAttribute('data-rule-node'))"
            )
            for node_id in node_ids:
                page.click(f'#rulesTreePane [data-rule-node="{node_id}"]')
                # For intent/waiver tables that start empty, add one row so inputs are audited
                if node_id == "mf_waivers":
                    add_btn = page.locator("#btnMfAddWaiver")
                    if add_btn.count() > 0:
                        add_btn.click()
                elif node_id.startswith("pi_"):
                    add_btn = page.locator(
                        "#rulesEditorPane .jlc-mf-preset-bar button[id^='btnPiAdd']"
                    )
                    if add_btn.count() > 0:
                        add_btn.first.click()
                res = page.evaluate(audit_js, "#rulesModalBackdrop")
                if res["missing"]:
                    all_missing.append({"tab": tab, "node": node_id, "missing": res["missing"]})
                if res["dupIds"]:
                    all_dups[f"{tab}/{node_id}"] = res["dupIds"]

        assert not all_missing, f"Unlabeled controls in Design Rules modal: {all_missing}"
        assert not all_dups, f"Duplicate IDs in Design Rules modal: {all_dups}"

        page.click("#btnRulesCancel")

        # 3. Review & Versions workspaces
        for ws in ("review", "versions"):
            btn = page.locator(f'.eds-rail [data-ws="{ws}"]')
            if btn.count() > 0:
                btn.click()
                ws_audit = page.evaluate(audit_js, f"#ws-{ws}")
                assert not ws_audit["missing"], (
                    f"Unlabeled controls in ws-{ws}: {ws_audit['missing']}"
                )
                assert not ws_audit["dupIds"], f"Duplicate IDs in ws-{ws}: {ws_audit['dupIds']}"

        browser.close()
