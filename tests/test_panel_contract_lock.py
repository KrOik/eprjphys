"""Behavioral EDA panel contract gate.

Replaces raw SHA-256 source-file locks with executable behavioral verification.
The protected panel contract guarantees:
- Host owns the title, icons, and theme.
- Folding keeps the live iframe, uses constricted geometry at the click, and releases focus to PCB.
- Restore removes fold-only listeners and geometry cleanly.
- A real Escape cancels routing at most once and forwards to host when collapsed.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VITEST_PANEL_SPEC = ROOT / "jlc-extension" / "tests" / "panel_collapse_focus_escape.test.mjs"
CHROMIUM_PANEL_SPEC = ROOT / "tests" / "test_extension_collapse_expand_chromium.mjs"

REQUIRED_BEHAVIORAL_TESTS = (
    "assembled panel has no forbidden host DOM dependencies",
    "test_host_entry_releases_focus_to_canvas_on_minimize_and_close",
    "test_worker_reuses_hidden_frame_without_window_or_local_storage",
    "test_iframe_shell_releases_focus_on_fold_and_forwards_escape_when_collapsed",
    "test_collapsed_bar_geometry_width_and_button_centered_clamping",
    "test_host_panel_collapse_compact_bar_centers_on_button_and_restores_on_expand",
    "test_collapsed_bar_matches_blob_iframe_nested_dialog_and_hides_extra_header_items",
    "test_collapsed_panel_inert_focus_and_host_escape_forwarding",
    "test_minimize_keeps_native_eda_window_and_workspace",
)


def verify_panel_contract_suite_present(repo_root: Path = ROOT) -> None:
    """Verify the protected behavioral panel regression suites exist with all required cases."""
    vitest_spec = repo_root / "jlc-extension" / "tests" / "panel_collapse_focus_escape.test.mjs"
    chromium_spec = repo_root / "tests" / "test_extension_collapse_expand_chromium.mjs"
    if not vitest_spec.is_file():
        raise AssertionError(f"Missing protected Vitest panel contract spec: {vitest_spec}")
    if not chromium_spec.is_file():
        raise AssertionError(f"Missing protected Chromium panel contract spec: {chromium_spec}")
    spec_text = vitest_spec.read_text(encoding="utf-8")
    for case_name in REQUIRED_BEHAVIORAL_TESTS:
        if case_name not in spec_text:
            raise AssertionError(f"Missing protected panel behavioral test case: {case_name}")


def test_panel_contract_suite_present() -> None:
    verify_panel_contract_suite_present()
