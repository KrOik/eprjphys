"""Browser regression for independent PCB keys and the real assembled iframe."""

import shutil
import subprocess
from pathlib import Path

import pytest


def test_assembled_panel_has_no_host_dom_dependencies() -> None:
    ext = Path(__file__).resolve().parents[1] / "jlc-extension"
    for file in ("iframe/index.html", "dist/index.js", "task_module.js"):
        source = (ext / file).read_text(encoding="utf-8")
        for token in (
            "window.parent",
            "window.top",
            "frameElement",
            "lc_modal_dialog__",
            "data-dialog-tagitem",
            "eprjphys.panel.reveal",
            "bindNativeFoldEscape",
            "sys_Environment.getTheme",
            "sys_Window.getTheme",
            "sys_PanelControl.getTheme",
        ):
            assert token not in source, f"{file} depends on {token}"


@pytest.mark.parametrize("origin", ["https://host.test", "https://plugin.test"])
def test_hidden_panel_does_not_claim_pcb_escape(origin: str) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is unavailable")
    result = subprocess.run(
        [node, "tests/test_native_panel_pcb_escape.mjs", origin],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=45,
    )
    if any(
        msg in result.stderr
        for msg in (
            "Cannot find module 'playwright'",
            "Executable doesn't exist",
        )
    ):
        pytest.skip("Playwright or its browser is unavailable")
    assert result.returncode == 0, result.stderr
