"""Browser accessibility regression test for Design Rules modal and workbench panels.

EDS.FormField / EDS.TableControl and static ws_physics.html label contracts live in
``jlc-extension/tests/form_label_accessibility.test.mjs``.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
IFRAME_HTML = REPO_ROOT / "jlc-extension" / "iframe" / "index.html"


def _find_chrome() -> str | None:
    for candidate in ("/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"):
        if Path(candidate).is_file():
            return candidate
    return shutil.which("google-chrome") or shutil.which("chromium")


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
        confirm_ok = page.locator("#edsConfirmBackdrop.open #btnConfirmOk")
        if confirm_ok.count() > 0:
            confirm_ok.click()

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
