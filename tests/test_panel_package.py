"""Exercise the packaged iframe through its DOM and the EDA host boundary."""

from __future__ import annotations

import hashlib
import json
import os
import runpy
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "jlc-extension"


@pytest.mark.browser
def test_packaged_panel_download_and_clipboard(tmp_path, engine_wheel):
    builder = runpy.run_path(str(EXT / "build_eext.py"))
    packaged = os.getenv("EPRJPHYS_TEST_EEXT")
    if packaged:
        out = Path(packaged)
        wheel = out.with_name(engine_wheel.name)
    else:
        wheel = engine_wheel
        out = builder["build_eext"](EXT, tmp_path / "test.eext", embed_wheel=wheel)
    with zipfile.ZipFile(out) as archive:
        html = archive.read("iframe/index.html")
        manifest = archive.read("bundle/manifest.json")
        metadata = json.loads(manifest)
        payload = archive.read("bundle/" + wheel.name)
        assert payload == wheel.read_bytes()
        assert metadata["sha256"] == hashlib.sha256(payload).hexdigest()
        builder["validate_engine_wheel"](payload, builder["project_engine_version"](ROOT))
    with sync_playwright() as pw:
        channel = os.environ.get("EPRJPHYS_PLAYWRIGHT_CHANNEL")
        if not channel and not Path(pw.chromium.executable_path).exists():
            if (
                os.name == "nt"
                and Path(
                    os.environ["PROGRAMFILES"], "Google/Chrome/Application/chrome.exe"
                ).exists()
            ):
                channel = "chrome"
            else:
                pytest.skip("Install Playwright Chromium or set EPRJPHYS_PLAYWRIGHT_CHANNEL")
        browser = pw.chromium.launch(channel=channel)
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_default_timeout(7000)
        # Nothing in the page can contact the user's engine or external services.
        origin = "http://127.0.0.1:49123/"
        assets = {
            origin + "iframe/index.html": ("text/html; charset=utf-8", html),
            origin + "bundle/manifest.json": ("application/json", manifest),
            origin + "bundle/" + wheel.name: ("application/octet-stream", wheel.read_bytes()),
        }

        def intercept(route):
            asset = assets.get(route.request.url)
            if asset:
                route.fulfill(content_type=asset[0], body=asset[1])
            else:
                route.abort()

        page.route("**/*", intercept)
        page.add_init_script("""
          window.copies = [];
          window.files = [];
          window.eda = {
            sys_Window: { getCurrentTheme: async () => 'dark' },
            sys_FileSystem: {
              getExtensionFile: async name => name.startsWith('bundle/')
                ? (await fetch('/' + name)).blob() : null,
              saveFile: async (blob, name) => files.push([name, blob.size]),
            },
          };
          Object.defineProperty(navigator, 'clipboard', {
            value: {writeText: async () => { throw Error('denied'); }},
          });
          document.execCommand = action => {
            const field = document.querySelector('dialog[open] textarea');
            if (action !== 'copy' || !field) return false;
            copies.push(field.value);
            return true;
          };
        """)
        page.goto(origin + "iframe/index.html")
        assert not errors
        page.locator("#connPill").click()
        page.locator("#engineDownloadWheel").click()
        page.wait_for_function("files.length === 1")
        assert page.evaluate("files") == [[wheel.name, wheel.stat().st_size]]
        page.locator("#engineCopyWheel").click()
        page.locator("#engineTabAdvanced").click()
        page.locator("#engineAgentSetup > summary").click()
        assert not page.locator("#engineCopyCodex").is_visible()
        page.locator("#engineManualConfig > summary").click()
        page.locator("#engineCopyCodex").click()
        page.wait_for_function("copies.length === 2")
        assert page.evaluate("copies") == [
            f'uv tool install --python ">=3.11" --reinstall-package eprjphys ".\\{wheel.name}"',
            "eprjphys kit info --codex-config stdio",
        ]
        assert page.locator("#engineDrawer textarea").count() == 0
        assert not errors
        browser.close()


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("EPRJPHYS_LIVE_EDA") != "1", reason="Requires a running EDA panel")
def test_live_eda_panel_is_ready():
    """Probe a running installation without launching a daemon or opening a board."""
    cli = shutil.which("eprjphys") or sys.executable
    args = [cli] if cli != sys.executable else [cli, "-m", "eprjphys"]
    result = subprocess.run(
        [*args, "workbench", "peers", "--engine", "daemon", "--response-detail", "full"],
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=True,
    )
    status = json.loads(result.stdout)
    assert status["ok"] and status["bridge_attached"]
    version = json.loads((EXT / "extension.json").read_text("utf-8"))["version"]
    assert any(
        peer["is_ready"]
        and peer["client_id"].startswith("eprjphys-ui-")
        and str(peer["bridge_version"]).removesuffix("-dev") == version
        for peer in status["peers"]
    ), f"No ready EDA panel for {version}"
